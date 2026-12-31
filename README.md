# Dynamic Warehouse Inventory Placement Optimization

A multi-period optimization framework for inventory placement and regional demand fulfillment across a distribution center network. The project jointly optimizes warehouse allocation, manual versus automated picking-area selection, and fulfillment decisions under inventory, storage, throughput, and transportation cost constraints.

The framework uses **Python, Pyomo and HiGHS**, with a rolling-horizon planning approach that updates decisions as forecasts and inventory positions evolve. All data, costs, infrastructure and results are synthetic and illustrative.

**Current release:** V0.7.0 — six matched allocation policies, automation throughput sensitivity, and optional password-protected guest experiments. The optimization engine remains V0.3. This is a single-host decision-support prototype.

## Run the dashboard, API and worker

```bash
cp .env.example .env
docker compose up --build -d
```

Open [the dashboard](http://127.0.0.1:8501) to explore synthetic reference benchmarks, inventory allocation, fulfillment and solver performance. The local dashboard defaults to read-only until operator credentials are configured. Configure both an API key and a dashboard password (at least 12 characters) in the local .env file to enable live operator workflows. [Swagger UI](http://127.0.0.1:8000/docs) remains available for direct API access. The worker runs one isolated job at a time
and persists history in SQLite and a shared volume.

For local Python execution, authentication, cancellation, resource controls,
and deployment instructions, see [deployment guide](docs/DEPLOYMENT.md).
The API binds to loopback; keep it private. The previous CLI and notebooks remain available.

## Matched strategy comparison (V0.7)

Six placement policies (manual, greedy, myopic area/network and rolling
area/network), identical synthetic inputs, and a common dispatch LP.
The bundled 30-SKU, 12-week benchmark varies automated throughput at
80%, 100% and 120%. The dynamic placement MILP uses tightened per-arc Big-M
bounds, active-only exclusivity cliques, and validated heuristic MIP warm
starts; the strategy study runs policy-capacity combinations in parallel across
CPU cores and supports custom dimensions (`--skus`, `--weeks`), `--mip-gap`,
`--workers`, and optional first-stage integer lookahead (`--relax-future`).
See [strategy study and guest deployment](docs/STRATEGY_STUDY.md).
The optional guest page runs a bounded 6-SKU, 4-week experiment without
access to private jobs. Existing V0.3 replay/CLI and V0.6 HTTPS remain available.

## Optional public portfolio deployment

V0.6 adds a separate reference-only API and read-only dashboard, on an isolated
Docker bridge without a job volume or credentials. The private stack remains
available via SSH tunnel. Guest execution is disabled until a separate password is configured. To start both stacks locally:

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
```

The included reference results in `results/dynamic_demo/` and `results/dynamic_small/` are reproducible examples; write experimental runs to separate directories. Solver timing and time-limited incumbent quality can vary by machine and solver version.

Open the notebooks:

```bash
python -m jupyter lab
```

For a lightweight installation without the notebook stack, install only `python -m pip install -e ".[app,dashboard,dev]"`. The `warehouse-optimize` CLI alias accepts the same arguments.

## Reference dynamic experiment

30 SKUs, 3 DCs, 5 destination regions, 12 weeks, seed 42, 26,406 realized units of demand. The planning solve budget is two seconds per weekly optimization, with a 3% target MILP gap.

| Policy | Direct cost | Shortage penalty | Total objective | Fill rate |
|---|---:|---:|---:|---:|
| Greedy | $44,732 | $28,599 | $73,331 | 90.73% |
| One-week MILP | $41,380 | $15,338 | $56,718 | 95.72% |
| Four-week MILP | $40,028 | $27,472 | $67,501 | 92.25% |

The one-week policy reduces modeled objective cost by 22.7% relative to greedy; the four-week policy reduces it by 8.0%. The four-week policy has lower direct cost but worse service than the one-week policy. Its mean recorded planning optimality gap was 20.4% versus 1.8% for the one-week policy. This illustrates the importance of measuring both solution quality and realized operational outcomes. These results are illustrative, not estimates of actual business savings.

See [dashboard guide](docs/DASHBOARD.md) for navigation and operator workflows. See [the technical evaluation](docs/TECHNICAL_EVALUATION.md) for solver diagnostics and interpretation, and [model evolution](docs/MODEL_EVOLUTION.md) for the earlier reference benchmarks.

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
| [00 — LP fundamentals](notebooks/00_optimization_fundamentals_pyomo.ipynb) | LP formulation, geometry, simplex, duality, sensitivity, transportation |
| [00b — MILP fundamentals](notebooks/00b_milp_fundamentals_pyomo.ipynb) | Integer domains, branch-and-bound, LP relaxation, tight Big-M |
| [01 — Data generation](notebooks/01_data_generation.ipynb) | Synthetic inputs and validation |
| [02 — Baseline allocation](notebooks/02_baseline_allocation.ipynb) | Manual, ABC and greedy policies |
| [03 — Core optimization](notebooks/03_core_optimization.ipynb) | Independent DC MILP, diagnostics and validation |
| [04 — Network allocation](notebooks/04_network_allocation.ipynb) | Joint inventory allocation and regional fulfillment |
| [05 — Rolling horizon](notebooks/05_rolling_horizon.ipynb) | Stateful planning, actual dispatch and policy replay |

The fundamentals notebooks include separate exercise solutions. The implementation notebooks import the same package used by the batch pipeline.

## Repository layout

```text
configs/                 Reproducible scenario configuration
docs/                    Model formulation, evolution and evaluation
notebooks/               Fundamentals and executable model walkthroughs
results/                 Synthetic reference runs
src/warehouse_optimizer/
    dynamic_data.py       Scenario and forecast vintages
    inventory_state.py    State transition and independent validation
    dynamic_optimization.py  Tightened placement MILP, warm-start and dispatch LP
    rolling_horizon.py    Policy replay and state ledger
    strategies.py         Matched six-policy rules and parallel policy runner
    strategy_study.py     Capacity-sensitivity CLI and parallel study orchestration
    dynamic_pipeline.py   Batch I/O and run manifest
    network.py            Single-period network formulation
    optimization.py       Independent DC formulation
src/warehouse_app/        REST API, durable queue, result service and worker
tests/                    Feasibility, accounting and application tests
src/warehouse_dashboard/  Streamlit dashboard and REST client
Dockerfile                API and optimization worker image
Dockerfile.dashboard      Lightweight dashboard image
docker-compose.yml        Private API + worker + dashboard deployment
docker-compose.public.yml Isolated public demo overlay
Dockerfile.public         Reference-only API image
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

- Scale beyond monolithic MILP for large catalogs (10k–200k+ SKUs) via Lagrangian / Dantzig–Wolfe capacity decomposition and vectorized array storage.
- Analyze sensitivity to service penalties, capacity and forecast errors across multiple scenarios.
- Add inventory relocation, transfer lead times and rehandling costs.
- Evaluate uncertainty and service-level constraints.
- Extend the API and containerized single-host service with monitoring and production-oriented data contracts.
- Evaluate optional Kubernetes manifests, external observability, and production security controls as requirements grow.

No real enterprise data or company-specific operating assumptions are required to reproduce the examples.
