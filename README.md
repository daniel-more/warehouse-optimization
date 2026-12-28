# Dynamic Warehouse Inventory Placement Optimization

Personal technical interview preparation for the Gap Inc. Sr. Manager, Logistics Analytics & Optimization role. All data are synthetic and illustrative. Target readiness: January 6, 2027; optional advanced preparation through January 10.

## Day 1: start here

1. Create and activate a virtual environment:
   - macOS/Linux: `python3 -m venv .venv` then `source .venv/bin/activate`
   - Windows PowerShell: `py -m venv .venv` then `.venv\Scripts\Activate.ps1`
2. Install: `python -m pip install -r requirements.txt`.
3. Launch: `python -m jupyter lab`. Choose the Python kernel from this environment.
4. Open `notebooks/00_optimization_fundamentals_pyomo.ipynb` and work in sequence.
5. Attempt independent exercises before opening `notebooks/00_optimization_fundamentals_pyomo_solutions.ipynb`.
6. Record your assessment score. Target 16/20 and no critical gaps.

The notebooks are standalone, so no project package installation or external dataset is necessary. The teaching examples use the open-source HiGHS solver via Pyomo, with a brief SciPy comparison. Day 1 uses continuous decisions and Day 2 introduces discrete decisions; both are deliberately single-period; do not treat the results as implementable slotting decisions without operational validation.

## Day 2: MILP fundamentals

Open notebooks/00b_milp_fundamentals_pyomo.ipynb for the six-hour module. Attempt the exercises before notebooks/00b_milp_fundamentals_pyomo_solutions.ipynb. No additional dependencies beyond the Pyomo Day 1 version. Both notebooks are standalone.

The four-SKU warehouse now distinguishes physical placements from picks and compares split LP, exclusive MILP and whole-carton MILP. The Day 1 notebooks are retained unchanged.

## Incremental roadmap
| Day | Focus |
|---|---|
| 1 | LP, geometry, simplex, duality, transport, basic warehouse allocation |
| 2 | MILP, exclusive assignments, cartons, branch-and-bound, relaxation |
| 3 | Synthetic SKU data and baselines |
| 4 | Full warehouse MILP |
| 5 | Sparse scalable formulations and benchmarking |
| 6 | Multi-period inventory balances and rolling horizon |
| 7 | Simulation and uncertainty |
| 8 | Production packaging, validation and tests |
| 9 | CI/CD and deployment |
| 10 | ML, statistics and system design |
| 11 | Mock interview |

The following Day 3 section documents the initial implemented package, tests, configs and sample results. No Git remote is configured. If desired, initialize locally using `git init`.

## Day 3 — production-first sprint (working batch MVP)

**Release 0.1.0.** Day 1 and 2 are reference notebooks, unchanged. This version implements reproducible synthetic data, three baseline allocation policies, a sparse Pyomo/HiGHS carton + exclusive assignment MILP, independent validation, solver diagnostics and a CLI. Each DC is independent; no network-level transfer or shared inventory is modeled. Real forecasting, occupied-slot balances, API, Docker/CI, scheduled runs, security and actual cloud deployment are not yet implemented. This is a local demonstration, not a production service.

### Quick start
From repository root, activate the existing virtual environment (or create it as above).

    python -m pip install -r requirements.txt
    python -m pip install -e ".[dev]"
    python -m pytest -q
    python -m warehouse_optimizer --config configs/demo.json --output results/my_run

For only the runnable batch application (without Jupyter), install with the second command. The installed CLI alias warehouse-optimize accepts identical arguments. Use configs/small.json for a fast smoke test. configs/benchmark_1000.json is an optional larger single-DC example. The solver limit is **per DC**, not a whole-job SLA. Use a new output directory for each run; old output files with the same names are replaced. The JSON manifest is written last; this prototype does not provide transactional publication or concurrent run locking.

### Learning and demonstration (six hours)
- **90 min** — notebooks/01_data_generation.ipynb: inspect synthetic history, forecast, ABC and resource input contracts.
- **90 min** — notebooks/02_baseline_allocation.ipynb: run feasible manual, ABC and greedy policies, compare cost/service.
- **180 min** — notebooks/03_core_optimization.ipynb: understand the model, compare actual output, examine LP bound, run CLI/tests and practice the interview story.

### How the code fits together

    config → data.generate → validate_inputs
        → baseline.allocate → optimization.optimize (independent DCs)
        → validate_solution → metrics.evaluate + utilization
        → CSVs and run_manifest.json

The notebooks import these same functions. Read src/warehouse_optimizer/optimization.py for the equations and solver lifecycle; validation.py reconstructs constraints from output rows rather than trusting a solver success flag.

### Sample run: results/demo
100 distinct global SKUs, three DCs (300 SKU/DC combinations), twelve weeks of synthetic historical observations, seed 42, per-DC time budget 8 seconds, requested MIP tolerance 1%.

| Policy | Penalized objective | Picking cost | Unit fill rate |
|---|---:|---:|---:|
| Manual only | $68,953.65 | $9,552.43 | 63.66% |
| ABC | $18,835.01 | $12,211.70 | 96.04% |
| Greedy | $17,884.53 | $11,261.22 | 96.04% |
| Optimized | $17,444.90 | $10,821.59 | 96.04% |

Relative to greedy, the selected MILP plan lowers the modeled picking expense by $439.64 (3.90%) and penalized objective by 2.46%, with unchanged unit service. This is a synthetic one-week comparison, not realized or annualized financial savings. The manual-only cost is not comparable at equal service. All three DCs returned validated MILP candidates within requested gap. See solver_diagnostics.csv for actual bound, relative gap, elapsed time and source. Timing depends on hardware and the solver build.

### Output contracts
- sku_planning.csv, historical_demand.csv, capacity.csv: exact input snapshot
- allocation_*.csv: one row per SKU/DC, selected area, cartons, placed/picked/unmet units
- comparison.csv: direct picking cost, modeled shortage penalty, objective and service
- utilization.csv: storage and picking time by DC and area
- solver_diagnostics.csv: termination, incumbent, bound, actual gap, model size, time and fallback source
- run_manifest.json: configuration, package versions, metrics and diagnostics; written after validation

A time-limited solver result is accepted only if an incumbent exists, it independently passes constraints, its objective matches extraction, and its cost is no worse than the greedy fallback for that DC. The fallback is not a proof of optimality. A solver label of optimal may reflect the specified tolerance rather than zero gap. The sample does not represent a deployed service or actual Gap data.

### Initial scaling smoke test
A second actual run with 1,000 SKUs in one DC (5,752 variables; 7,710 constraints) built in 0.168 s and solved in 2.122 s, yielding a validated MILP plan and ~0.00026% reported relative gap. It used the same per-DC budget and 1% target. Summary and diagnostics are under results/benchmark_1000; reproduce the full outputs with configs/benchmark_1000.json. This is a single synthetic test, not a full scalability study or a performance guarantee.

### Day 3 checkpoint
The original plan was to extend the model to rolling horizon. Version 0.2.0 below first adds joint network allocation, then we will handle occupied slots and incoming stock.

## Version 0.2.0 — Joint DC network allocation

The original 0.1.0 mode remains available. The new network mode changes the input grain: demand is SKU–customer region and available inventory is global SKU stock; **DC and manual/auto allocation are decisions**. No DC-level inventory pool is generated in network mode.

### Run either mode
From the extracted repository root:

    python -m pip install -e ".[dev]"
    python -m pytest -q
    python -m warehouse_optimizer --config configs/demo.json --output results/my_independent
    python -m warehouse_optimizer --config configs/network_small.json --output results/my_small_network
    python -m warehouse_optimizer --config configs/network_demo.json --output results/my_network

For notebook use install requirements.txt, then open notebooks/04_network_allocation.ipynb. The new notebook imports the same package. The previous Day 1–3 notebooks are unchanged. Set "exclusive": false in a copy of the network config to allow a SKU to occupy both areas of an individual DC. The default true enforces exclusive area **within each DC**, not a single DC across the network.

### Normalized inputs
| Table | Key | Contents |
|---|---|---|
| sku_master | sku | category, physical volume, carton size, assumed shortage penalty |
| dc_master | dc | illustrative location coordinate |
| regions | region | illustrative demand region coordinate |
| historical_demand | sku, region, week | synthetic actual units |
| demand_forecast | sku, region | rounded mean of last four historical weeks |
| available_inventory | sku | one shared, unallocated stock pool |
| dc_area_capacity | dc, area | physical storage and picking minutes |
| sku_dc_area_parameters | sku, dc, area | eligibility, picking cost and minutes |
| inbound_cost | sku, dc | per placed unit |
| outbound_cost | dc, region | per picked unit |

The coordinate is synthetic, not actual city or distance data. The capacity generator assumes network-wide design shares and does not allocate forecast or stock to a DC. Source tables are reproducible and saved with each run. Historical observations train a naive forecast; no future realization is used. This is one-week planning, not a real demand forecasting benchmark.

### Model and policies
For each eligible SKU–DC–area, integer cartons K and continuous expected picks Q to each demand region; placement is carton size × K. Shared stock constrains the sum of placement across every DC. Demand balances on SKU–region, not SKU–DC. Storage uses placed quantities; throughput uses picks. Optional binary Y limits one area per SKU/DC and has a tight physical carton upper bound. Inbound charges placed stock, outbound and picking charges fulfilled units. Shortage penalty is a proxy, not realized financial cost.

- **Sequential:** fix each SKU/region to the DC with the lowest inbound + outbound unit cost (ignores warehouse constraints). Allocate a carton-rounded share of available stock to each DC using its assigned demand. Then solve the restricted area model with those routing and quota locks. This is a transparent sequential heuristic, not an optimized network master problem. The second stage is mathematically separable by DC but implemented as one restricted solve for simplicity.
- **Joint:** remove the route and quota locks and solve the complete network model. Because shared inventory couples the DCs, independent DC solves are no longer globally exact. The validated sequential plan is feasible in the joint model, and the joint engine retains the better of it and a joint greedy plan as fallback. Both modes use the same source data, objective and physical constraints.

Time limit applies once per policy solve (not per DC); model build and fallback time are reported separately. A positive MIP gap tolerance means a solver label of optimal is not necessarily an exact zero-gap proof. Independently validate global stock, eligibility, cartons, exclusive placement if enabled, warehouse capacity, demand balance and fulfillment against placement. Never publish an invalid or more expensive candidate than the validated fallback. No warm start is implemented yet. A feasible all-shortage plan exists because service is penalized, not a hard constraint.

### Actual reference network run
configs/network_demo.json: 60 SKUs, 3 DCs, 5 regions, seed 42, 6,042 units forecast demand. Both sequential and joint returned validated MILP incumbents. Reported objective gap: 0.510% for restricted sequential, 0.0245% for joint, within requested 1% tolerance. Solver/interface time was about 3.81s and 1.97s respectively on the test machine; this is not a scalability guarantee.

| KPI | Sequential | Joint |
|---|---:|---:|
| Unit fill rate | 93.52% | 96.79% |
| Units fulfilled (expected) | 5,650.76 | 5,848.00 |
| Inbound cost | $1,928.31 | $2,052.43 |
| Picking cost | $5,468.66 | $5,341.38 |
| Outbound cost | $2,098.45 | $2,232.95 |
| Direct operating/transport cost | $9,495.42 | $9,626.76 |
| Assumed shortage penalty | $5,043.46 | $2,516.87 |
| Penalized objective | $14,538.88 | $12,143.63 |

16.47% improvement in penalized objective, +3.26 percentage points unit fill, and 1.38% increase in direct expense because more demand is served. Do not present the objective difference as financial savings or compare it to the old independent-DC demo (different input assumptions). All data and costs are synthetic.

### Outputs and limitations
results/network_demo and results/network_small are actual reference runs. Each contains normalized input CSVs, sequential route and stock quota CSVs, separate placement/flows/unmet tables for each method, comparison/utilization/diagnostics, and JSON manifest. Use a new output directory for experiments. Upstream unallocated stock is stock minus total placements; placed-but-unpicked inventory is placement minus regional flows. A SKU can split across DCs. No already-occupied slots, transfers, dynamic inventory, sourcing lead times, order affinity, delivery SLA, hard service floor, API, cloud deployment or scheduling is implemented yet. The model uses continuous expected picking units, so fractional units can appear in results. All source tables are dense at current demonstration scale, with sparse eligible optimization arcs; a large-scale solution will require further memory-aware data preparation and decomposition.

Next milestone: rolling-horizon inventory state, incoming replenishment and occupied capacity, then packaging the workflow for API/Docker and deployment.
