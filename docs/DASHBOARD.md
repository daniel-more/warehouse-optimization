# V0.5–V0.7 — Interactive decision-support dashboard

The Streamlit frontend communicates through the REST API only. It does not
import or run the optimizer, read the job database, or mount the result volume.
Synthetic reference benchmarks are mounted read-only into the API from the host
(`${WAREHOUSE_REFERENCE_HOST_DIR:-./results}:/app/reference:ro`) and discovered
dynamically at request time through read-only catalog endpoints. Private job
results remain under the API-key protected job routes.

## Start or upgrade

From the repository root, retain your existing .env and named volume. Do not
overwrite an existing API key or use `docker compose down -v`.

```bash
docker compose up --build -d
docker compose ps
docker compose logs -f dashboard
```

Use `sudo docker compose` if your user requires it. Existing V0.4 jobs and results
remain available because the Compose project and volume names are unchanged.
The default dashboard URL is http://127.0.0.1:8501 and API URL is
http://127.0.0.1:8000/docs. The container-to-container API address is
`http://api:8000`. Both host ports remain loopback-only.

If running directly with Python, install `python -m pip install -e ".[app,dashboard,dev]"`,
start the API and worker as described in DEPLOYMENT.md, then run in a third
terminal from the repo root:

```bash
python -m streamlit run src/warehouse_dashboard/app.py
```

Set the API URL and both secrets in the same environment for local operator
access. The native API's reference directory defaults to the repository's
`results/`. Set `WAREHOUSE_REFERENCE_DIR` explicitly when starting elsewhere.
By default, the local private API sets `WAREHOUSE_SHOWCASE_IDS=*` so any valid
run folder containing `run_manifest.json` and `comparison.csv` under `results/`
is discovered immediately—click **Refresh data** in the sidebar after running a
new CLI experiment without rebuilding or restarting containers. Ensure mounted
host directories are readable by container UID `10001` (for example,
`chmod -R a+rX results/` on Linux hosts).

## Navigation

- **Overview:** Unified executive and strategy landing page. Displays four KPI
  cards (lowest modeled objective, fill rate, direct operating cost, cost per
  fulfilled unit with deltas vs greedy baseline), a stacked cost breakdown,
  demand fill rate chart, a cleanly rounded policy comparison table, and weekly
  realized performance. For multi-capacity six-strategy benchmarks, `Overview`
  organizes results into **Policy comparison** and **Automation throughput
  sensitivity** tabs and provides a **Hide S01 Manual baseline** toggle so
  `S02`–`S06` differences are easy to inspect. Shortage penalty is always
  reported separately from direct operating cost, not as cash savings.
- **Network allocation:** Policy and week filters, DC/area placement,
  regional fulfillment heatmap, operational capacity utilization, and a
  collapsible searchable SKU-level allocation table (filtering to active rows
  by default).
- **Inventory dynamics:** Policy and SKU filters, automated inventory
  conservation residual check, upstream vs DC ending stock, weekly receipts,
  placements and picks, forecast vs actual demand, and a collapsible SKU-week
  inventory ledger with CSV downloads.
- **Solver diagnostics:** Split planning from actual dispatch; compare runtime
  by week, reported optimality gaps against the configured target MIP gap,
  time-limit hits, and collapsible per-week solver records.
- **Scenario configuration:** Choose a **Six-strategy benchmark**
  (`strategy_study`) or **Dynamic replay** (`dynamic`) preset and customize
  dimensions, seed, capacities/horizon, solve time limit, target MIP gap,
  holding costs, and **LP future lookahead (`t ≥ 1`)** (`relax_future`).
  Visitors can preview and download JSON; signed-in operators can submit a live
  job, track 2-second auto-polling progress with a live tail of `execution.log`
  and cancel button, and immediately visualize completed results inline or jump
  straight into **Overview** / **Network allocation**.
- **Guest experiments** *(public mode when named invite codes or `WAREHOUSE_GUEST_PASSWORD` are configured)*:
  Invite-code protected bounded runner for six-strategy experiments with
  custom **SKUs (2–10)**, **Weeks (2–4)**, and **Random seed** at **100%
  automated throughput** (3 DCs, 5 regions). Shows remaining run quota and
  expiry, auto-polls every 2 seconds, and renders immediate 4-tab drill-down
  (**Overview**, **Network & capacity**, **Inventory & demand**, **Solver
  diagnostics**).
- **Experiment history** *(private operator mode)*: Job status table with
  formatted timestamps and runtimes, manual refresh, cancel, one-click **Open in
  analytical views**, event history, inline summary, and two-experiment
  comparison (warning when configurations differ).

Select any discovered reference benchmark from the sidebar (by default
`Six-strategy matched benchmark`, `12-week network benchmark`, and `4-week small
benchmark`, plus any local runs under `results/` when `WAREHOUSE_SHOWCASE_IDS=*`),
or switch to a completed live job after operator sign-in. Click **Refresh data**
in the sidebar to pick up newly written local scenario folders (including
compact `large_scale_study` runs, which render **Overview** and **Solver
diagnostics** without multi-GB per-SKU ledgers) or completed jobs.
Legacy independent and network runs can be viewed in summary/history and
downloaded, while dynamic-only charts require dynamic or strategy-study tables.

## Enable operator access

Read-only mode is the default. To turn on live submissions and job history,
set both the existing WAREHOUSE_API_KEY and a separate
WAREHOUSE_DASHBOARD_PASSWORD (at least 12 characters) in the server's local
.env. Use unique high-entropy secrets; do not commit them. For example, generate
a dashboard password with `openssl rand -hex 24` in a private terminal, then
edit .env and keep file permissions restricted. Existing .env files from V0.4
need only the new keys appended; do not reset the API key.

```ini
WAREHOUSE_DASHBOARD_PORT=8501
WAREHOUSE_DASHBOARD_PASSWORD=<your-long-random-password>
```

Restart/recreate the services after changes (`docker compose up -d`).
Sign in under **Operator sign in** in the sidebar. The dashboard password is
checked server-side and the API key stays in server-side environment variables;
only protected REST requests carry it. Public sessions do not query the job
queue, submit, cancel or view live jobs. Logout clears the session's private
selections and prepared downloads.

This is a single shared operator password, not multi-user identity management.
Keep private via SSH until a TLS reverse proxy, external access controls and
rate limiting are configured. Do not expose the raw API, Streamlit or
Kubernetes control-plane ports directly. K3s migration and HTTPS are separate
milestones.

## Private Oracle VM verification

After deploying to the VM, run on your **Mac**:

```bash
ssh -N -L 8502:127.0.0.1:8501 oracle-vm
```

Open http://localhost:8502. A separate tunnel for Swagger is optional.
The dashboard's backend uses Docker's internal service network, so the
dashboard tunnel alone is sufficient. Run a small scenario in operator mode
and refresh the experiment history until completed. Verify that you can
select the live output and download the CSV. Check `docker compose ps` and
`docker stats` on the VM. Build images natively on ARM64; verify the actual
Streamlit/PyArrow/HiGHS packages on the target architecture.

## Resource design and validation

The dashboard uses a separate lightweight image with Streamlit, Plotly,
Pandas and Requests, no Pyomo or HiGHS. Compose limits it to 0.5 CPU and
1 GiB RAM, the API to 0.5 CPU and 512 MiB, and worker to one CPU and 4 GiB.
Public browsing never schedules solver work. The worker remains singleton.

The release tests exercise public reference discovery and showcase filtering,
formatting helpers, operator login and logout, read-only preview, live dynamic
and strategy-study submission, progress polling, cancellation, and all
analytical pages. Docker and ARM64 builds must be verified on the user's host.
