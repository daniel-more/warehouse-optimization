# V0.7 — Matched policy comparison

The project compares six inventory-placement policies on the same synthetic
network, actual demand, forecast vintages, receipt sequence, initial inventory,
costs, and capacities. All policies use the same realized-demand dispatch LP
once placement has been committed. No future realized demand is used in planning.

| Policy | DC placement | Area assignment | Lookahead |
|---|---|---|---|
| S01 | Rules | Manual new placements | 1 week |
| S02 | Rules | Greedy | 1 week |
| S03 | Rule ceilings | MILP | 1 week |
| S04 | Joint network MILP | MILP | 1 week |
| S05 | Rule ceilings | MILP | 4 weeks |
| S06 | Joint network MILP | MILP | 4 weeks |

## Business rules

For each SKU/region, rank DCs by outbound transportation cost, with DC ID as
deterministic tie breaker. Prioritize requests by shortage penalty, then
forecast quantity. Consume virtual opening inventory in the ranked DCs before
assigning new placement cartons. Use available upstream stock and aggregate
free DC storage to calculate whole-carton placement ceilings, allocating to
the next cheapest DC if a ceiling is reached. Unallocated stock stays upstream.
Aggregate DC storage is a coarse bound; it does not guarantee zone feasibility.

For S02, eligible automated SKU/DC pairs are ranked by picking cost savings per
automated processing minute:
`(manual_pick_cost - auto_pick_cost) / auto_pick_minutes`.
The heuristic reserves opening inventory space and conservatively reserves
processing minutes for opening stock, then checks remaining whole-carton
availability, DC quota, space, eligibility, throughput and area exclusivity.
Remaining feasible cartons go to manual picking. A carton can contain more
units than its forecast throughput; dispatch picks partial units and carries
the remainder. S01 uses the same rule ceilings and no new automated placement.
Opening automation inventory is still available to the common dispatch LP:
S01 is a manual-*placement* benchmark, not elimination of an existing
automation asset.

For S03/S05, add `sum_a carton_i * K[t,i,j,a] <= quota[t,i,j]` to the
placement MILP. Quotas are ceilings, not forced placements. S05 fixes the
future ceilings in each planning window using a rule-based forecast roll-forward
from the current inventory state; later forecasts are from that same vintage.
The area MILP may choose less than a ceiling; future targets are recomputed
each week. This is a policy-scope comparison, not an exact decomposition of
the unrestricted MILP. Rule targets are recalculated using each strategy's own
inventory state. All strategies have identical exogenous inputs, but endogenous
states diverge. Dispatch can serve all regions from all feasible DCs, regardless
of the placement routing rule. Integrated policies may use the existing
unrestricted cost-ranked heuristic as a feasible fallback.

## Experiment

Default: 30 SKUs, 3 DCs, 5 regions, 12 weeks, seed 42, exclusivity enabled,
target relative MIP gap 5% (`--mip-gap 0.05`), and 2-second default per-week
solver time limit (`--time-limit 2`).
Three matched datasets differ *only* in automated pick minutes at 80, 100,
and 120% of the base value; no changes to storage, demand, initial inventory,
costs, or receipts. Both lookaheads share a one-second MILP time limit in the
bundled reference study; dispatch shares the same configured limit. Different
horizons can have different achieved gaps and heuristic fallbacks, so results
do not establish that one planning policy is inherently superior.

```bash
# Default 30-SKU, 12-week, 3-capacity study (parallel across CPU cores)
python -m warehouse_optimizer.strategy_study --output results/my_study --time-limit 30

# Fast 30-SKU study using first-stage integer lookahead (week 0 exact, weeks t >= 1 LP)
python -m warehouse_optimizer.strategy_study --output results/my_study_fast --time-limit 30 --mip-gap 0.03 --relax-future

# Custom dimensions (e.g. 100 SKUs, 12 weeks)
python -m warehouse_optimizer.strategy_study --skus 100 --weeks 12 --capacity 80 100 120 --time-limit 30 --mip-gap 0.05 --relax-future --output results/my_study_100

# Bounded small smoke test (6 SKUs, 4 weeks, single worker by default)
python -m warehouse_optimizer.strategy_study --small --capacity 100 --output results/my_guest_test --time-limit 1
```

### CLI options and parallel execution

| Flag | Default | Description |
|---|---|---|
| `--output` | *(required)* | Output directory for CSVs and `run_manifest.json` |
| `--small` | off | Preset for 6 SKUs, 4 weeks (used by the guest demo; defaults to `--workers 1`) |
| `--skus` | `30` (`6` with `--small`) | Override number of synthetic SKUs |
| `--weeks` | `12` (`4` with `--small`) | Override simulation length in weeks |
| `--capacity` | `80 100 120` | Unique automation throughput percentages to evaluate |
| `--time-limit` | `2.0` | Per-week MILP/LP solver time budget in seconds |
| `--mip-gap` | `0.05` | Relative MIP optimality gap tolerance |
| `--workers` | auto (`1` for `--small`) | Parallel worker processes across `(capacity, policy)` runs |
| `--relax-future` | off | Keep week-0 placement strictly integer/exclusive; relax forecast weeks $t \ge 1$ to continuous LP lookahead |
| `--seed` | `42` | Random seed for synthetic dataset generation |

When `workers > 1`, `run_study` flattens all `len(capacities) × 6` policy runs
into a single `ProcessPoolExecutor` scheduled heaviest-first (`S06`, `S05`, ...,
`S01` across all requested capacities) with single-threaded HiGHS and BLAS per
worker. Outputs are reassembled in canonical capacity and policy order, so
parallel runs match sequential outputs and row ordering. `--small` (and any run
with `n_skus <= 6` and `weeks <= 4` when `--workers` is unset) defaults to
`workers=1` to avoid process-spawn memory overhead inside the 1 GiB guest demo
container.

With `--relax-future`, rolling policies (`S05`, `S06`) still commit strictly
validated whole-carton, area-exclusive week-0 placements while approximating
provisional future weeks $t \ge 1$ continuously, greatly reducing branch-and-bound
time on multi-week windows. The flag is recorded as `relax_future` in
`run_manifest.json`.

The default horizon is four weeks for S05/S06 (shrinks at end of replay).
Synthetic datasets are generated once per study. Root
comparison/inventory/flow/weekly files refer to 100% (or the single requested
capacity); `sensitivity.csv` contains all policy-capacity totals and
`sensitivity_diagnostics.csv` all solve records. Input capacity CSV holds base
capacity; auto minutes are scaled by the capacity percent in sensitivity. Full
inputs are provided for replication. Runtime and solver incumbents can vary by
hardware and package version.

## Interpretation

Compare S02-S01 (value of greedy automation placement), S03-S02 (area
optimization), S04-S03 (network integration), S05-S03 (rolling-area),
S06-S04 (rolling-network), S06-S05 (network integration in a rolling
setting). Report direct cost separately from lost-sales penalty. The
objective is a decision metric, not verified financial savings.
Mean planning gap is based on rows with a finite bound; absent gaps are not
zero. Planning seconds record solver timing, not total end-to-end runtime.
Heuristic weeks count non-solver planning; baseline policies are always
heuristic. Inspect per-week solver diagnostics and service levels before
drawing conclusions. No causal or real-company claims are made.

## Bundled reference results (100% auto throughput)

| Policy | Modeled objective | Direct cost | Fill rate | Mean reported planning gap |
|---|---:|---:|---:|---:|
| S01 Manual | $169,196 | $31,833 | 57.21% | — |
| S02 Greedy | $70,376 | $43,327 | 91.98% | — |
| S03 Myopic area | $64,165 | $44,219 | 94.14% | 4.62% |
| S04 Myopic network | $57,221 | $41,255 | 95.55% | 3.14% |
| S05 Rolling area | $70,251 | $43,056 | 92.07% | 18.34% |
| S06 Rolling network | $68,966 | $41,301 | 92.03% | 24.74% |

The one-week network policy has the lowest observed modeled objective,
18.7% below greedy, with 3.57 percentage points better fill rate. The
direct modeled cost is 4.8% lower. The four-week network model has a much
larger mean reported planning gap under the same one-second time budget;
this warrants a solver-budget sensitivity study before claiming a
structural disadvantage of longer horizons. The greedy policy has the
same result at 100% and 120%, suggesting no additional benefit from
extra throughput for that rule on this sample. The one-week network
objective rises slightly at 120% despite relaxed capacities: this is
realized replay performance under time-limited planning, not proof that
additional capacity makes the optimal mathematical objective worse.
All 18 results use 26,406 realized demand units each; all 216 actual
dispatch solves returned a solver solution.

## Guest execution and deployment

The existing public URL remains readable without authentication. Guest
experiments are a separate page with an optional password, not access to
the private operator portal. Set a distinct 16+ character
`WAREHOUSE_GUEST_PASSWORD` in the VM's existing .env; blank disables guest
execution. Keep .env private. Use a strong random password and communicate
it privately. Guest API has no host port, no private data mounts, no private
credentials. It runs only fixed six-policy small experiments; capacity
must be 80/100/120. A server-side token is scoped to one session's latest
job, expires after two hours, and is revoked at logout. There is one running
guest job globally, 30 seconds between starts per session, ten starts per
hour globally, five failed login attempts per minute, and a 150-second
subprocess timeout. These are in-memory limits: restarting the guest service
clears sessions, counters and results. No guest history is retained. Guest
subprocess CPU is capped at 0.75 cores and guest container RAM at 1 GiB.
Private and guest workers may contend for CPU; avoid private solves during
an invited demo. This is a bounded shared-password portfolio demo, not a
multi-tenant production identity system. Nginx remains the only internet
listener for the application; existing HTTPS setup is unchanged.

### Upgrade V0.6 (Mac then Oracle VM)

Merge the release into your existing repo; preserve .env and private volume.
Ensure all three reference directories contain **only bundled synthetic** files.
The build now fails if benchmark files are missing, and the reference API
health endpoint rejects missing benchmark data.

```bash
git add -f results/dynamic_demo/ results/dynamic_small/ results/strategy_study/
git diff --cached --stat
# Review, commit and push the code/config/docs with synthetic outputs.
```

On the VM pull the commit, edit .env, then build only the three distinct images
sequentially. Use sudo if required by your Docker installation.

```bash
git pull --ff-only
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml build api
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml build dashboard
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml build public-api
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml up -d --no-build
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml ps
```

Mac: omit sudo. Do not remove volumes or run an upgrade during active jobs.
The private operator and guest services reuse the built optimizer image; the
public dashboard reuses the built dashboard image. No new ports or Nginx
changes are required. Verify all six services healthy, public reference
catalog includes strategy_study, Guest experiments requires a password,
unauthenticated visitors cannot execute, guest cannot access private jobs,
and guest results are available only within its session. Test a small
experiment on both Mac and VM; confirm elapsed runtime. Run
`bash scripts/check_public.sh YOUR_DOMAIN` from an external machine.
Rotate or disable guest access by editing .env and recreating guest-api:
```bash
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml up -d --no-build --force-recreate guest-api
```
Do not expose the guest API through Nginx. Use the existing public site only.
