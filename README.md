# Dynamic Warehouse Inventory Placement Optimization

[![CI](https://github.com/daniel-more/warehouse-optimization/actions/workflows/ci.yml/badge.svg)](https://github.com/daniel-more/warehouse-optimization/actions/workflows/ci.yml)

A multi-period optimization framework for inventory placement and regional demand fulfillment across a distribution center network. The project jointly optimizes warehouse allocation, manual versus automated picking-area selection, and fulfillment decisions under inventory, storage, throughput, and transportation cost constraints.

The framework uses **Python, Pyomo and HiGHS**, with a rolling-horizon planning approach that updates decisions as forecasts and inventory positions evolve. All data, costs, infrastructure and results are synthetic and illustrative.

**Current release:** V0.7.0+ — six matched allocation policies, automation throughput sensitivity, live-discovered read-only showcase benchmarks, named guest invite codes, GitHub Actions CI, and an additive pure-NumPy Lagrangian decomposition engine scaling to 200,000+ SKUs. The exact V0.3 Pyomo/HiGHS MILP engine remains intact alongside the large-scale solver. This is a single-host decision-support prototype.

## Run the dashboard, API and worker

```bash
cp .env.example .env
docker compose up --build -d
```

Open [the dashboard](http://127.0.0.1:8501) to explore synthetic reference benchmarks, inventory allocation, fulfillment and solver performance. Reference directories under `./results` are mounted read-only into the API (`WAREHOUSE_REFERENCE_HOST_DIR`) and discovered dynamically (`WAREHOUSE_SHOWCASE_IDS=*` locally), so adding or refreshing local runs only requires clicking **Refresh data** in the sidebar—no Docker image rebuild is needed. The local dashboard defaults to read-only until operator credentials are configured. Configure both an API key and a dashboard password (at least 12 characters) in the local `.env` file to enable live operator workflows (`dynamic` replays and `strategy_study` benchmarks with 2-second auto-polling progress and immediate result views). [Swagger UI](http://127.0.0.1:8000/docs) remains available for direct API access. The worker runs one isolated job at a time
and persists history in SQLite and a shared volume.

For local Python execution, authentication, cancellation, resource controls,
and deployment instructions, see [deployment guide](docs/DEPLOYMENT.md).
The API binds to loopback; keep it private. The previous CLI and notebooks remain available.

## Matched strategy comparison (V0.7)

Six placement policies (manual, greedy, myopic area/network and rolling
area/network), identical synthetic inputs, and a common dispatch LP.
The bundled 30-SKU, 12-week benchmark (`results/strategy_study/`) varies automated
throughput at 80%, 100% and 120% under a 30-second solve budget, 3% target MIP gap,
and first-stage integer lookahead (`--relax-future`). The dynamic placement MILP
uses tightened per-arc Big-M bounds, active-only exclusivity cliques, and validated
heuristic MIP warm starts; the strategy study runs policy-capacity combinations in
parallel across CPU cores and supports custom dimensions (`--skus`, `--weeks`),
`--mip-gap`, `--workers`, and `--relax-future`.
See [strategy study and guest deployment](docs/STRATEGY_STUDY.md).
The optional guest page runs bounded 2–10 SKU, 2–4 week experiments at 100%
automated throughput (with custom random seed) using named invite codes,
2-second auto-polling, and immediate 4-tab exploration without access to
private jobs. Existing V0.3 replay/CLI and V0.6 HTTPS remain available.

## Large-scale Lagrangian decomposition (up to 200,000 SKUs)

For large catalogs where a monolithic Pyomo/HiGHS MILP cannot fit in memory, an
additive pure-NumPy Lagrangian engine (`array_model.py`, `lagrangian.py`,
`large_scale_study.py`) dualizes only the 12 shared DC storage and picking
constraints (6 for fixed-placement dispatch), solving all $N$ per-SKU
subproblems independently with exact binary area exclusivity, deflected Polyak
multiplier updates, Volume primal averaging, strict integer feasibility repair,
and independent accounting validation.

- **Verified against exact Pyomo MILP:** Valid global lower bounds (`LB <= MILP`) and `+1.33%` primal gap on 100 SKUs (`0.28 s` vs `0.91 s` for HiGHS) with `< 1e-12` accounting agreement against V0.3 `transition`.
- **200,000-SKU synthetic benchmarks (single-process pure NumPy):** Solves a single week of `200,000 SKUs × 3 DCs × 5 regions` in `33.1 s` (`2.14%` proven duality gap, `−43.9%` objective vs greedy, `1.45 GB` peak RSS), and completes a full 4-week, 3-policy rolling-origin replay in `~2.5 min` (`96.61%` vs `89.01%` greedy fill rate, `−26.3%` objective).
- See [Lagrangian scaling guide](docs/LAGRANGIAN_SCALING.md) for the derivation, scaling ladder, and CLI usage.

## Optional public portfolio deployment

V0.6/V0.7 adds a separate reference-only API and read-only dashboard on an isolated
Docker bridge without a job volume or credentials. The public API mounts the host
reference directory read-only (`./results:/app/reference:ro`) and serves only
curated showcase IDs (`WAREHOUSE_PUBLIC_SHOWCASE_IDS` or `showcase.json`), so
updating showcase datasets does not require rebuilding images. The private stack
remains available via SSH tunnel. Guest execution is disabled until at least one
named invite code is issued via `warehouse_app.guest_invites` (or an optional
shared fallback password is configured). To start both stacks locally:

```bash
docker compose -f docker-compose.yml -f docker-compose.public.yml build api
docker compose -f docker-compose.yml -f docker-compose.public.yml build dashboard
docker compose -f docker-compose.yml -f docker-compose.public.yml build public-api
docker compose -f docker-compose.yml -f docker-compose.public.yml up -d --no-build
```

The public instance is at http://127.0.0.1:8502; the private operator dashboard
is still at http://127.0.0.1:8501. Follow
[public HTTPS deployment](docs/PUBLIC_DEPLOYMENT.md) for DNS, firewall,
Nginx/Certbot, isolation checks, and rollback. The release contains no
company-specific data or live credentials.

## Overview

The framework implements three progressively richer optimization modes:

| Mode | Config | Decisions |
|---|---|---|
| Independent DC (V0.1) | `configs/demo.json` | Manual/automated area allocation within each DC |
| Joint network (V0.2) | `configs/network_demo.json` | Shared inventory allocation across DCs, picking areas and demand regions |
| Dynamic network (V0.3) | `configs/dynamic_demo.json` | Multi-period placement, fulfillment and inventory carryover |

The current model uses mixed-integer linear programming (MILP) for placement and a linear program (LP) for actual dispatch. Demand forecasts are defined by SKU, destination region and period; the DC allocation is a decision, not a forecast input.

## Architecture

```mermaid
flowchart TD
    A[Inventory state and forecast vintage] --> B[Pyomo placement MILP]
    C[Scheduled upstream receipts] --> B
    D[Cost, capacity and eligibility] --> B
    B --> E[Commit first-week carton placement]
    E --> F[Fixed-placement dispatch LP]
    G[Observed regional demand] --> F
    F --> H[Inventory state transition and validation]
    H --> I[Realized KPIs and solver diagnostics]
    H --> A
```

Only the current period's placement decisions are executed. Future plans are provisional; actual fulfillment cannot revise committed placements. All policies are evaluated on the same synthetic realized demand and receipt sequence.

## Quick start

Python 3.10+ is required. From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip install -e ".[app,dashboard,dev]"
python -m pytest -q
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`.

Run the small smoke test, dynamic replay, or matched six-policy strategy study as separate commands:

```bash
python -m warehouse_optimizer --config configs/dynamic_small.json --output results/my_small
python -m warehouse_optimizer --config configs/dynamic_demo.json --output results/my_demo
python -m warehouse_optimizer.strategy_study --capacity 80 100 120 --time-limit 30 --output results/my_study
python -m warehouse_optimizer.strategy_study --skus 100 --weeks 12 --capacity 80 100 120 --time-limit 30 --relax-future --output results/my_study_100
python -m warehouse_optimizer.large_scale_study --skus 200000 --weeks 4 --output results/my_scale_200k
```

The included reference showcase results in `results/dynamic_demo/`, `results/dynamic_small/`, and `results/strategy_study/` are reproducible examples; write experimental runs to separate directories (local Compose setups auto-discover new folders under `results/` after clicking **Refresh data** in the dashboard). Solver timing and time-limited incumbent quality can vary by machine and solver version.

Open the notebooks:

```bash
python -m jupyter lab
```

For a lightweight installation without the notebook stack, install only `python -m pip install -e ".[app,dashboard,dev]"`. The `warehouse-optimize` CLI alias accepts the same arguments.

## Reference dynamic experiment

30 SKUs, 3 DCs, 5 destination regions, 12 weeks, seed 42, 26,406 realized units of demand (`configs/dynamic_demo.json`, `results/dynamic_demo/`). The planning solve budget is 10 seconds per weekly optimization, with a 3% target MILP gap and first-stage integer lookahead (`relax_future: true`, keeping week-0 placements exact and relaxing forecast weeks $t \ge 1$).

| Policy | Direct cost | Shortage penalty | Total objective | Fill rate |
|---|---:|---:|---:|---:|
| Greedy | $44,732 | $28,599 | $73,331 | 90.73% |
| One-week MILP | $41,353 | $15,163 | $56,516 | 95.73% |
| Four-week MILP (`relax_future`) | $41,119 | $16,945 | $58,064 | 95.23% |

All 24 weekly MILP planning solves (12 one-week + 12 four-week) reach the 3% gap tolerance without hitting the time limit (mean reported gaps 2.25% and 1.79%, respectively). The one-week policy reduces modeled objective cost by 22.9% relative to greedy (+5.0 percentage points fill rate); the four-week policy reduces it by 20.8% (+4.5 percentage points) and achieves the lowest direct operating cost ($41,119), while trailing slightly on realized shortages (1,259 vs 1,127 unmet units) under deterministic forecast errors and saturated storage. These results are illustrative, not estimates of actual business savings.

See [dashboard guide](docs/DASHBOARD.md) for navigation and operator workflows, [strategy study](docs/STRATEGY_STUDY.md) for the matched six-policy comparison, [the technical evaluation](docs/TECHNICAL_EVALUATION.md) for the earlier V0.3 2-second unrelaxed diagnostic baseline, and [model evolution](docs/MODEL_EVOLUTION.md) for earlier reference benchmarks.

## Mathematical model

The model minimizes inbound placement, picking, outbound transportation, inventory holding, and unmet-demand penalty over the forecast horizon. It enforces:

- Shared upstream inventory conservation and carton integrity.
- SKU/DC/picking-area inventory conservation across periods.
- Regional demand balance and nonnegative shortage.
- Pre-pick storage capacity and weekly picking throughput.
- SKU eligibility and optional area exclusivity within each DC.

The complete formulation, parameters and operational interpretation are in [05 — Rolling horizon](notebooks/05_rolling_horizon.ipynb) and [mathematical formulation](docs/MATHEMATICAL_FORMULATION.md).

## Notebooks

| Notebook | Focus |
|---|---|
| [01 — Data generation](notebooks/01_data_generation.ipynb) | Synthetic inputs and validation |
| [02 — Baseline allocation](notebooks/02_baseline_allocation.ipynb) | Manual, ABC and greedy policies |
| [03 — Core optimization](notebooks/03_core_optimization.ipynb) | Independent DC MILP, diagnostics and validation |
| [04 — Network allocation](notebooks/04_network_allocation.ipynb) | Joint inventory allocation and regional fulfillment |
| [05 — Rolling horizon](notebooks/05_rolling_horizon.ipynb) | Stateful planning, actual dispatch and policy replay |

The implementation notebooks import the same package used by the batch pipeline.

## Repository layout

```text
.github/workflows/ci.yml GitHub Actions CI (full pytest, Compose validation, Docker smoke tests)
configs/                 Reproducible scenario configuration
docs/                    Model formulation, scaling, evolution, dashboard and deployment guides
notebooks/               Executable model walkthroughs
results/                 Curated synthetic showcase runs (dynamic_small, dynamic_demo, strategy_study)
src/warehouse_optimizer/
    dynamic_data.py       Scenario and forecast vintages
    inventory_state.py    State transition and independent validation
    dynamic_optimization.py  Tightened placement MILP, warm-start and dispatch LP
    rolling_horizon.py    Policy replay and state ledger
    strategies.py         Matched six-policy rules and parallel policy runner
    strategy_study.py     Capacity-sensitivity CLI and parallel study orchestration
    array_model.py        Vectorized NumPy scenario, V0.3 bridge and validator
    lagrangian.py         Lagrangian decomposition solver, primal repair and dualized dispatch
    large_scale_study.py  200k-SKU CLI benchmark and compact dashboard exporter
    dynamic_pipeline.py   Batch I/O and run manifest
    network.py            Single-period network formulation
    optimization.py       Independent DC formulation
src/warehouse_app/        REST API, dynamic catalog, durable queue, guest invite store and worker
tests/                    Feasibility, accounting, Lagrangian, guest, catalog, formatting and UI tests
src/warehouse_dashboard/
    app.py                Streamlit navigation, operator auth and auto-polling job runner
    client.py             REST client, Dataset and in-memory MemoryDataset adapter
    views.py              Overview, network, inventory and solver-diagnostics views
    strategy_views.py     Matched six-policy wrapper and 4-tab guest experiment UI
    formatting.py         Table preparation, number rounding and chart color palette
Dockerfile                API and optimization worker image
Dockerfile.dashboard      Lightweight dashboard image
docker-compose.yml        Private API + worker + dashboard deployment
docker-compose.public.yml Isolated public demo overlay
Dockerfile.public         Reference-only API image (mounts host showcase read-only)
deploy/nginx/             ACME bootstrap and HTTPS proxy templates
scripts/setup_https.sh    Host HTTPS configuration
scripts/check_public.sh   External smoke checks
scripts/smoke_api.py      End-to-end API smoke test
```

## Data and output contracts

Inputs include SKU and location master data, inventory, area capacities, eligibility, costs, arrivals, actual demand and forecast vintages. Forecast vintages use only observations prior to the planning origin and a known synthetic promotion calendar.

Dynamic runs write:

| Output | Description |
|---|---|
| `comparison.csv` | Total realized cost and service by policy |
| `weekly.csv` | Weekly cost, service, inventory and placement metrics |
| `inventory.csv` | Opening inventory, arrivals, placements, picks and ending balance |
| `flows.csv`, `shortages.csv` | Realized fulfillment and unmet demand |
| `utilization.csv` | Pre-pick storage and processing capacity utilization |
| `solver_diagnostics.csv` | Solve status, incumbent, bound, gap, runtime and fallback source |
| `run_manifest.json` | Configuration, package versions and summary metrics |
| `input_*.csv` | Input snapshots for reproducibility |

All proposed solutions are independently validated. On solver failure or time limit, a feasible heuristic can be used as fallback. The solver's reported optimal status may reflect the configured MIP tolerance.

## Limitations and development roadmap

The current version assumes deterministic forecasts, known receipts, immediate allocation, fixed capacities, linear costs, lost sales and continuous fulfillment quantities. Explicit relocations, transfer lead times, terminal inventory targets and uncertainty are not modeled.

Planned extensions:

- Extend the pure-NumPy Lagrangian decomposition solver from $H=1$ myopic placement to multi-period $H=4$ rolling lookahead at 200k+ SKUs.
- Add discrete pick-slot constraints, non-stationary velocity-decay regimes, paid re-slotting / relocation, and multi-item order split-shipment evaluation.
- Analyze sensitivity to service penalties, capacity and forecast errors across multiple scenarios.
- Evaluate uncertainty and service-level constraints.
- Extend the API and containerized single-host service with monitoring and production-oriented data contracts.
- Evaluate optional Kubernetes manifests, external observability, and production security controls as requirements grow.

No real enterprise data or company-specific operating assumptions are required to reproduce the examples.
