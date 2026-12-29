# V0.5 — Interactive decision-support dashboard

The Streamlit frontend communicates through the REST API only. It does not
import or run the optimizer, read the job database, or mount the result volume.
The synthetic reference benchmarks are embedded into the API image and served
through dedicated read-only endpoints. Private job results remain under the
existing API-key protected job routes.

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
`results/`. Set WAREHOUSE_REFERENCE_DIR explicitly when starting elsewhere.

## Navigation

- **Executive summary:** lowest modeled objective, the corresponding fill
  rate and unmet demand, cost components, policy comparison and weekly
  realized performance. The dashboard does not label an assumed shortage
  penalty as actual financial savings.
- **Scenario configuration:** choose a dynamic preset, modify dimensions,
  seed, horizon, time limit, target gap and holding costs. Visitors can
  preview/download JSON; operators can submit an actual job.
- **Network allocation:** policy and week filters, DC/area placement,
  regional fulfillment heatmap, capacity utilization and SKU placement.
- **Inventory dynamics:** policy/SKU filters, upstream/DC ending stock,
  receipts, placement and picks, reconciliation residual and forecasts versus
  actual demand.
- **Solver diagnostics:** split planning from actual dispatch; compare runtime,
  gaps, time-limit termination and incumbent/fallback records.
- **Experiment history:** operator-only job status, manual refresh, cancel,
  event history, results and two-experiment comparison. Comparison warns when
  configurations differ. The source selector lets operators explore completed
  jobs on the other analytical pages.

Select a public reference (4-week or 12-week) from the sidebar. Live jobs
can be selected after operator sign-in and successful completion. The dashboard
supports the richer dynamic output tables; legacy independent and network
runs can be viewed in summary/history and downloaded, but some dynamic
charts are unavailable.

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

The release tests exercise public reference endpoints, operator login and
logout, read-only preview, live submission, cancellation, and all analytical
pages. Docker and ARM64 builds must be verified on the user's host.
