# V0.6/V0.7 — Containerized optimization service and dashboard

The API wraps the optimization engine (`dynamic`, `strategy_study`, and legacy
`independent`/`network` modes) with FastAPI, SQLite, a dynamic read-only
reference catalog, and a separate single-host worker. The CLI and notebooks
remain available alongside the HTTP service. The application can run without
cloud services. Docker Compose is the first deployment target; Kubernetes is a
future deployment option, not a requirement.

For the optional isolated public demo, see [Public HTTPS deployment](PUBLIC_DEPLOYMENT.md). Do not reverse-proxy the private dashboard or API.

## Start with Docker Compose

Install Docker Engine or Docker Desktop with Compose. From the repository root:

```bash
cp .env.example .env
docker compose up --build -d
docker compose ps
docker compose logs -f worker
```

Open http://127.0.0.1:8501 (dashboard), http://127.0.0.1:8000/docs (Swagger) and http://127.0.0.1:8000/health. See [dashboard guide](DASHBOARD.md) for V0.5 workflows and configuration.
The published port binds to loopback only, intentionally. To stop:

```bash
docker compose down
```

The named volume `warehouse-data` persists SQLite and job files. Do not use
`docker compose down -v` unless you intend to delete the entire history.
The `api` container also mounts `${WAREHOUSE_REFERENCE_HOST_DIR:-./results}:/app/reference:ro`
read-only so reference benchmarks are discovered dynamically without rebuilding
images. This architecture assumes a local shared filesystem and a single host.
All containers run as UID 10001; an alternative writable data mount must be
writable by that UID, and the read-only host reference directory must be
readable/traversable by UID 10001 (`chmod -R a+rX results/`). CPU and memory
budgets are initial limits, not measured sizing guarantees.

## Run locally without Docker (Linux/macOS)

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[app,dashboard,dev]"
python -m pytest -q
```

Terminal 1:

```bash
python -m uvicorn warehouse_app.api.main:app --host 127.0.0.1 --port 8000
```

Terminal 2 (same environment and working directory):

```bash
python -m warehouse_app.worker
```

The worker requires POSIX file locking and process groups; use Linux
containers on Windows. Local data defaults to `app_data/`. Explicitly set
`WAREHOUSE_DATA_DIR` to the same absolute directory in both services if
running them from different working directories.

## First API experiment

In Swagger, submit `POST /api/v1/jobs` with a `dynamic` or `strategy_study` configuration (legacy `independent` and `network` modes are also accepted):

```json
{
  "name": "Small rolling horizon",
  "config": {
    "mode": "dynamic",
    "n_skus": 6,
    "n_dcs": 2,
    "n_regions": 2,
    "weeks": 4,
    "seed": 42,
    "horizons": [1, 4],
    "time_limit": 2,
    "mip_gap": 0.02,
    "exclusive": true,
    "relax_future": false,
    "zone_holding": 0.06,
    "upstream_holding": 0.02
  }
}
```

Or submit a matched six-strategy study (`mode: "strategy_study"`, `capacities: [80, 100, 120]`, `relax_future: true` by default). The response has HTTP 202 and the UUID of the queued job. Poll `GET /api/v1/jobs/{id}` or `GET /api/v1/jobs/{id}/progress` until terminal status, then request results.

| Method | Path (under /api/v1) | Purpose |
|---|---|---|
| GET | /scenarios | Predefined scenario configurations (`strategy_study`, `dynamic`, `network`, `independent`) |
| GET | /scenarios/{id} | Specific configuration |
| GET | /references | Dynamically discovered synthetic reference benchmarks (filtered by `WAREHOUSE_SHOWCASE_IDS` / `showcase.json`) |
| GET | /references/{id}/files/{filename} | Download allowlisted file from a reference benchmark |
| POST | /jobs | Submit asynchronous job (202) |
| GET | /jobs | Paginated history (limit, offset) |
| GET | /jobs/{id} | State, config and runtime |
| GET | /jobs/{id}/progress | Live status, elapsed runtime, cancellation flag and last 12 lines of `execution.log` |
| GET | /jobs/{id}/events | Durable transition history |
| POST | /jobs/{id}/cancel | Cancel queued job or request active cancellation |
| GET | /jobs/{id}/results | Comparison KPIs, JSON |
| GET | /jobs/{id}/diagnostics | Solver diagnostics, JSON |
| GET | /jobs/{id}/files | Available output filenames |
| GET | /jobs/{id}/files/{filename} | Download output |

Results are only served after successful completion; queued, running,
failed and cancelled jobs return 409 for result requests. A completed
job may be based on validated feasible solver incumbents or the V0.3
heuristic fallback; completion does not establish exact optimality.
Missing IDs return 404; invalid requests 422; queue/history limit 429.

To run a scripted end-to-end smoke test:

```bash
python scripts/smoke_api.py
```

It submits the predefined small scenario and polls for results, diagnostics
and a CSV download. It does not delete its job.

## Job lifecycle and failure semantics

SQLite WAL supports API and worker access to the same volume. Transactional
`BEGIN IMMEDIATE` claims allow at most one running job. The worker additionally
holds an exclusive OS file lock that is inherited by the optimizer child.
A second worker cannot execute or recover jobs while that child lives.
On graceful shutdown the worker terminates the subprocess group. On an
abrupt interruption the child may continue until it exits; the lock
prevents a replacement worker from overlapping it. A stale running job
is marked failed on the next worker startup after lock release, not
silently retried. Queued and completed jobs survive restarts.

The job has a wall-clock timeout independent of the optimizer's per-solve
time limit. Running cancellation sends a process-group termination signal
and escalates after five seconds if needed. A cancellation accepted before
terminal commit wins over completion. Partial files and logs remain private.
Successful results are validated by the V0.3 engine, then the wrapper checks
the manifest and required CSVs and atomically publishes the result directory
on the same filesystem before marking the job completed. A crash between
publish and DB commit intentionally leaves an interrupted job failed;
resubmission is explicit. No exactly-once distributed guarantee is claimed.

Runtime state:

```text
app_data/                 (or /app/storage in containers)
  jobs.sqlite3             jobs and job_events
  worker.lock
  worker.heartbeat
  runs/<uuid>/
    config.json
    execution.log          operator-readable (last 12 lines via protected /jobs/{id}/progress)
    staging/               incomplete or failed outputs
    results/               validated outputs for successful jobs
```

API health verifies database connectivity. Worker health checks heartbeat
freshness, including during an active solve; it is not a proof of useful
solver progress.

## Configuration and exposure

| Environment variable | Default | Purpose |
|---|---|---|
| WAREHOUSE_DATA_DIR | app_data | Local state directory (`/app/storage` in Compose) |
| WAREHOUSE_REFERENCE_DIR | results | Directory scanned for synthetic reference benchmarks (`/app/reference` in Compose) |
| WAREHOUSE_REFERENCE_HOST_DIR | ./results | Host directory bind-mounted read-only into `api` at `/app/reference` |
| WAREHOUSE_SHOWCASE_IDS | unset (`*` in Compose) | `*` to discover all valid runs, comma-separated IDs to filter, or unset to fall back to `showcase.json`/all |
| WAREHOUSE_API_KEY | empty | Optional `X-API-Key` for all job endpoints |
| WAREHOUSE_DASHBOARD_PASSWORD | empty | Separate operator sign-in password (≥ 12 chars) for private dashboard |
| WAREHOUSE_DASHBOARD_PORT | 8501 | Compose loopback port for private dashboard |
| WAREHOUSE_MAX_ACTIVE | 8 | Maximum queued + running jobs |
| WAREHOUSE_MAX_HISTORY | 200 | Maximum retained job records |
| WAREHOUSE_JOB_TIMEOUT | 1800 | Whole-job wall-clock seconds |
| WAREHOUSE_POLL_SECONDS | 0.5 | Worker polling interval |
| WAREHOUSE_PORT | 8000 | Compose loopback port for private API |

Keep the service local or use an SSH tunnel until HTTPS and authentication
are configured. Set a strong API key via the environment before any
reverse-proxy exposure. Swagger's Authorize button accepts the X-API-Key.
The key protects all job endpoints, not per-user isolation; scenarios
and health are public. Never commit secrets. Public user-facing access
should additionally use HTTPS, rate limits, request size caps, separate
read-only benchmark access, and appropriate retention/backup policies.
No CORS wildcard, arbitrary paths or user-provided executable commands
are exposed. The API limits SKU/DC/region counts, horizon length, cost
values and solver limits. The existing CLI remains unrestricted by these
HTTP limits. History is capped; no automatic retention/deletion is included.
For a demo, monitor disk usage and reset/backup the entire volume offline
if needed. This is not a multi-tenant authenticated production system.

## Oracle Cloud VM

Verify host architecture and available resources with:

```bash
uname -m
nproc
free -h
df -h
docker compose version
```

The Dockerfile uses a standard Python image and depends on platform-specific
HiGHS wheels. Build natively on the target host; verify ARM64 support with the
actual build if the VM is Ampere. Open the UI securely using a tunnel from
your laptop (replace user and host):

```bash
ssh -L 8000:127.0.0.1:8000 user@vm-host
```

Then open http://localhost:8000/docs on your laptop. Do not expose the raw
API port to the internet. For a future public dashboard, terminate TLS
at a reverse proxy and require controlled job submission.

## Kubernetes migration

The same image can serve an API Deployment and a singleton worker
Deployment. Use one node, a shared local persistent volume and one worker;
SQLite and filesystem locks are not a distributed queue. Kubernetes Jobs
per experiment would require changing the queue executor and storage
coordination, or migrating to an external database and object storage.
Do not scale this worker horizontally. This release includes no Kubernetes
manifests and does not claim high availability.

## Validation status

GitHub Actions CI (`.github/workflows/ci.yml`) runs automatically on every push
and pull request to `main` (which is protected by required status checks):

- **Tests & security boundaries (Python 3.12):** enforces `.env` is untracked
  and runs the full `pytest` suite across all 10 test modules (core, network,
  dynamic MILP, six-strategy benchmark, Lagrangian decomposition, catalog/jobs,
  named guest invite codes, dashboard formatting, Streamlit `AppTest`, and
  public deployment boundaries).
- **Docker Compose & container smoke checks:** validates both
  `docker-compose.yml` and `docker-compose.public.yml`, builds all three images
  (`Dockerfile`, `Dockerfile.dashboard`, `Dockerfile.public`), verifies module
  imports and the read-only `guest_invites` CLI, and boots a hardened read-only
  `public-api` container against `./results:/app/reference:ro` to verify
  `/health`, `/api/v1/references`, and `404` on `/api/v1/jobs`.

When deploying to an ARM64 Oracle Cloud VM, build images natively on the target
host and run the smoke checks (`docker compose ps`, `scripts/check_public.sh`)
before treating the deployment as ready.
