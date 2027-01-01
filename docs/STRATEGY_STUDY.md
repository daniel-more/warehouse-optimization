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

Default CLI parameters: 30 SKUs, 3 DCs, 5 regions, 12 weeks, seed 42, exclusivity
enabled, target relative MIP gap 5% (`--mip-gap 0.05`), and 2-second default
per-week solver time limit (`--time-limit 2`).
Three matched datasets differ *only* in automated pick minutes at 80, 100,
and 120% of the base value; no changes to storage, demand, initial inventory,
costs, or receipts. The bundled reference showcase (`results/strategy_study/`)
is generated with `--time-limit 30 --mip-gap 0.03 --relax-future` so all four
MILP policies (`S03`–`S06`) finish within tolerance across all three capacity
levels; dispatch shares the same configured limit. Different horizons and
budgets can still produce different achieved gaps and heuristic fallbacks, so
results do not establish that one planning policy is inherently superior.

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

Generated with `--capacity 80 100 120 --time-limit 30 --mip-gap 0.03 --relax-future` (`results/strategy_study/`, seed 42, 26,406 realized demand units):

| Policy | Modeled objective | Direct cost | Shortage penalty | Fill rate | Auto util. | Mean reported planning gap |
|---|---:|---:|---:|---:|---:|---:|
| S01 Manual | $169,196 | $31,833 | $137,363 | 57.21% | 1.9% | — |
| S02 Greedy | $70,376 | $43,327 | $27,049 | 91.98% | 69.3% | — |
| S03 Myopic area | $62,193 | $44,858 | $17,336 | 94.85% | 82.5% | 1.04% |
| S04 Myopic network | $56,516 | $41,353 | $15,163 | 95.73% | 87.8% | 2.25% |
| S05 Rolling area | $62,467 | $44,718 | $17,749 | 94.73% | 84.2% | 0.77% |
| S06 Rolling network | $58,064 | $41,119 | $16,945 | 95.23% | 86.9% | 1.79% |

Key operational drivers on this synthetic benchmark:

- **Unlocking automation (`S01 → S02`):** Enabling greedy automated placements lifts automated picking utilization from 1.9% to 69.3%, cuts unmet demand from 11,300 to 2,119 units, and lowers the modeled objective by 58.4%.
- **Area MILP under fixed DC quotas (`S02 → S03`):** Optimizing picking-area assignments within the rule-based DC ceilings lifts fill rate by +2.87 percentage points and cuts total objective by 11.6%, though direct cost rises modestly ($44,858 vs $43,327) because fixed DC ceilings keep outbound shipping elevated ($11,817) while serving 758 additional units.
- **Joint DC + area optimization (`S03 → S04`):** Removing the DC rule ceilings lets the network MILP place stock closer to regional demand, cutting outbound transport by $2,750 ($9,067 vs $11,817) and lowering direct operating cost to $41,353 ($1.64/unit vs $1.78/unit for `S02 Greedy`). Relative to `S02 Greedy`, `S04` reduces total objective by 19.7%, lowers direct cost by 4.6%, and raises fill rate by +3.76 percentage points.
- **Multi-week lookahead (`S04 vs S06`, `S03 vs S05`):** With `--relax-future` and a 30-second budget, all 144 MILP planning solves across `S03`–`S06` at 80%/100%/120% capacity converge within the 3% gap tolerance (0 time-limit hits, 0 heuristic fallbacks) and all 216 actual dispatch LPs solve cleanly. `S06` achieves the lowest direct cost ($41,119 at 100%), yet under saturated pre-pick storage and deterministic forecast errors, pre-positioning for future forecast peaks leaves slightly more realized unmet demand (1,259 vs 1,127 units), putting `S04` ahead on realized objective at 100% ($56,516 vs $58,064). At 80% and 120% capacity, `S04` and `S06` converge closely ($57,160 vs $57,528 at 80%; $56,788 vs $56,866 at 120%).
- **Throughput sensitivity (`80% → 120%`):** `S02 Greedy` produces identical totals at 100% and 120% ($70,376) because pre-pick storage rather than automated picking minutes becomes binding. `S04`'s realized objective nudges slightly higher at 120% ($56,788 vs $56,516 at 100%), which reflects closed-loop replay dynamics under forecast error and MIP tolerance rather than a worse single-period optimum.

## Guest execution and deployment

The existing public URL remains readable without authentication. Guest
experiments are a separate page protected by **named invite codes** (or an
optional legacy shared password), with zero access to the private operator
portal, job database, or `warehouse-data` volume.

### Named invite codes (recommended)

Invite codes are stored as salted PBKDF2-HMAC-SHA256 hashes (never plaintext)
in an isolated SQLite database (`WAREHOUSE_GUEST_DB`, mounted on the dedicated
`guest-data` volume inside `guest-api`). Guest execution stays **disabled by
default** until at least one active invite exists (or `WAREHOUSE_GUEST_PASSWORD`
is set). Creating, extending, or revoking an invite takes effect immediately
with no container restart:

```bash
# Issue a named invite code (prints the code once; default 10 runs, 14-day expiry)
docker compose -f docker-compose.yml -f docker-compose.public.yml exec guest-api \
  python -m warehouse_app.guest_invites create --label "External Review A" --max-runs 10 --expires-days 14

# List active invites (add --all to include expired/exhausted/revoked)
docker compose -f docker-compose.yml -f docker-compose.public.yml exec guest-api \
  python -m warehouse_app.guest_invites list --all

# Top up runs or extend expiry without issuing a new code
docker compose -f docker-compose.yml -f docker-compose.public.yml exec guest-api \
  python -m warehouse_app.guest_invites extend inv_a1b2c3d4 --add-runs 5 --expires-days 14

# Immediately revoke an invite (invalidates active sessions right away)
docker compose -f docker-compose.yml -f docker-compose.public.yml exec guest-api \
  python -m warehouse_app.guest_invites revoke inv_a1b2c3d4
```

An optional 16+ character `WAREHOUSE_GUEST_PASSWORD` in `.env` remains supported
as a shared fallback; leave it blank to rely exclusively on named invite codes.

### Bounds and resource controls

`guest-api` has no host port, no private data mounts, and no private credentials.
Invited guests can customize **SKUs (`2`–`10`)**, **Weeks (`2`–`4`)**, and
**Random seed** at fixed **100% automated throughput** (3 DCs, 5 regions, all
six policies `S01`–`S06`, single worker `--workers 1`, `--relax-future`, 2-second
per-week solver limit). Completed runs return the full multi-table payload
(`comparison`, `weekly`, `inventory`, `flows`, `utilization`, `shortages`,
`solver_diagnostics`) in memory; the UI displays remaining quota/expiry,
auto-polls every 2 seconds while running, and immediately renders 4 analytical
tabs (**Overview**, **Network & capacity**, **Inventory & demand**, **Solver
diagnostics**) without persisting run files to disk.

A server-side bearer token is scoped to one session's latest job, expires after
two hours, and is revoked at logout or immediately upon invite revocation/expiry.
Safety limits: one running guest job globally, 30 seconds between starts per
session, ten starts per hour globally, per-invite run quota enforcement, five
failed login attempts per minute, and a 150-second subprocess timeout. Guest
subprocess CPU is capped at 0.75 cores and guest container RAM at 1 GiB.
Private and guest workers may contend for CPU; avoid private solves during
an invited demo. Nginx remains the only internet listener for the application;
existing HTTPS setup is unchanged.

### Upgrade and VM showcase management (Mac then Oracle VM)

Merge the release into your existing repo; preserve `.env` and the private
`warehouse-data` volume. Ensure the curated showcase directories under `results/`
contain **only synthetic** files. Reference benchmarks are mounted read-only
from the host (`./results:/app/reference:ro`) rather than baked into images:
- The private local API defaults to `WAREHOUSE_SHOWCASE_IDS=*` (auto-discovers
  every valid run folder in `results/`).
- The public API defaults to
  `WAREHOUSE_PUBLIC_SHOWCASE_IDS=dynamic_demo,dynamic_small,strategy_study` (or
  reads an optional `results/showcase.json` manifest) and its `/health` endpoint
  returns HTTP 503 if any configured showcase directory or required CSV is
  missing or unreadable.

```bash
git add -f results/dynamic_demo/ results/dynamic_small/ results/strategy_study/
git diff --cached --stat
# Review, commit and push the code/config/docs with synthetic outputs.
```

On the VM, pull the commit, verify host directory permissions so container UID
`10001` can read mounted benchmarks, edit `.env` if needed, then build only the
three distinct images sequentially. Use `sudo` if required by your Docker setup.

```bash
git pull --ff-only
chmod -R a+rX results/
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml build api
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml build dashboard
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml build public-api
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml up -d --no-build
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml ps
```

When you later refresh or add showcase datasets in `results/` without changing
application code, a `git pull --ff-only` and `chmod -R a+rX results/` updates
both APIs immediately without rebuilding any Docker image (click **Refresh data**
in the dashboard).

Mac: omit `sudo`. Do not remove volumes or run an upgrade during active jobs.
The private operator and guest services reuse the built optimizer image; the
public dashboard reuses the built dashboard image. No new ports or Nginx
changes are required. Verify all six services healthy, public reference
catalog includes `strategy_study`, `Guest experiments` requires a password,
unauthenticated visitors cannot execute, guest cannot access private jobs,
and guest results are available only within its session. Test a small
experiment on both Mac and VM; confirm elapsed runtime. Run
`bash scripts/check_public.sh YOUR_DOMAIN` from an external machine.
Rotate or disable guest access by editing `.env` and recreating `guest-api`:
```bash
sudo docker compose -f docker-compose.yml -f docker-compose.public.yml up -d --no-build --force-recreate guest-api
```
Do not expose the guest API through Nginx. Use the existing public site only.
