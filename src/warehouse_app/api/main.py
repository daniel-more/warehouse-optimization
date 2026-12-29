"""HTTP layer only. The solver runs exclusively in a separate process."""
import json
import secrets
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.responses import FileResponse
from fastapi.security import APIKeyHeader

from ..database import Conflict, JobStore, QueueFull
from ..result_service import allowed_file, available_files, records, result_dir
from ..settings import Settings
from .schemas import DynamicConfig, IndependentConfig, NetworkConfig, SubmitJob

SCENARIOS = {
    "dynamic_small": ("Small rolling horizon",
                      DynamicConfig(n_skus=6,
                                    n_dcs=2,
                                    n_regions=2,
                                    weeks=4,
                                    horizons=[1, 4],
                                    time_limit=2,
                                    mip_gap=.02)),
    "dynamic_demo": ("12-week network replay",
                     DynamicConfig(n_skus=30,
                                   n_dcs=3,
                                   n_regions=5,
                                   weeks=12,
                                   horizons=[1, 4],
                                   time_limit=2)),
    "network_small": ("Joint network",
                      NetworkConfig(n_skus=8,
                                    n_dcs=2,
                                    n_regions=3,
                                    weeks=12,
                                    time_limit=5,
                                    mip_gap=0)),
    "independent_small": ("Independent DC",
                          IndependentConfig(n_skus=20,
                                            n_dcs=1,
                                            weeks=12,
                                            time_limit=5,
                                            mip_gap=0)),
}


def create_app(settings=None):
    settings = settings or Settings()
    store = JobStore(settings)

    @asynccontextmanager
    async def lifespan(app):
        store.initialize()
        yield

    app = FastAPI(
        title="Warehouse Optimization API",
        version="0.5.0",
        lifespan=lifespan,
        description=
        "Synthetic network decision support with asynchronous, bounded optimization jobs."
    )
    header = APIKeyHeader(name="X-API-Key", auto_error=False)

    def require_key(key: Annotated[str | None, Depends(header)]):
        if settings.api_key and (not key or not secrets.compare_digest(
                key.encode(), settings.api_key.encode())):
            raise HTTPException(401, "Invalid or missing API key")

    protected = [Depends(require_key)]

    def job(id):
        row = store.get(str(id))
        if not row: raise HTTPException(404, "Job not found")
        return row

    def completed(id):
        row = job(id)
        if row["status"] != "completed":
            raise HTTPException(
                409, "Results are available only after successful completion")
        directory = result_dir(settings, str(id))
        if not directory.is_dir():
            raise HTTPException(503, "Result storage unavailable")
        return directory

    @app.get("/health")
    def health():
        try:
            with store.connect() as db:
                db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone()
        except Exception:
            raise HTTPException(503, "Database unavailable")
        return {"status": "ok", "version": "0.5.0"}

    @app.get("/api/v1/scenarios")
    def scenarios():
        return [{
            "id": id,
            "name": name,
            "config": cfg.model_dump()
        } for id, (name, cfg) in SCENARIOS.items()]

    @app.get("/api/v1/scenarios/{id}")
    def scenario(id: str):
        if id not in SCENARIOS: raise HTTPException(404, "Scenario not found")
        name, cfg = SCENARIOS[id]
        return {"id": id, "name": name, "config": cfg.model_dump()}

    @app.post("/api/v1/jobs",
              status_code=status.HTTP_202_ACCEPTED,
              dependencies=protected)
    def submit(payload: SubmitJob):
        try:
            return store.submit(payload.name, payload.config.model_dump())
        except QueueFull as e:
            raise HTTPException(429, str(e))

    @app.get("/api/v1/jobs", dependencies=protected)
    def jobs(limit: int = Query(50, ge=1, le=100),
             offset: int = Query(0, ge=0)):
        return store.list(limit, offset)

    @app.get("/api/v1/jobs/{id}", dependencies=protected)
    def get(id: UUID):
        return job(id)

    @app.get("/api/v1/jobs/{id}/events", dependencies=protected)
    def events(id: UUID):
        job(id)
        return store.events(str(id))

    @app.post("/api/v1/jobs/{id}/cancel",
              status_code=202,
              dependencies=protected)
    def cancel(id: UUID):
        try:
            row = store.request_cancel(str(id))
            if row is None: raise HTTPException(404, "Job not found")
            return row
        except Conflict as e:
            raise HTTPException(409, str(e))

    @app.get("/api/v1/jobs/{id}/results", dependencies=protected)
    def results(id: UUID):
        try:
            return records(allowed_file(completed(id), "comparison.csv"))
        except FileNotFoundError:
            raise HTTPException(503, "Result file unavailable")

    @app.get("/api/v1/jobs/{id}/diagnostics", dependencies=protected)
    def diagnostics(id: UUID):
        try:
            return records(
                allowed_file(completed(id), "solver_diagnostics.csv"))
        except FileNotFoundError:
            raise HTTPException(503, "Result file unavailable")

    @app.get("/api/v1/jobs/{id}/files", dependencies=protected)
    def files(id: UUID):
        return available_files(completed(id))

    @app.get("/api/v1/jobs/{id}/files/{filename}", dependencies=protected)
    def download(id: UUID, filename: str):
        try:
            path = allowed_file(completed(id), filename)
        except FileNotFoundError:
            raise HTTPException(404, "Output file not found")
        return FileResponse(path, filename=filename)

    # Public, immutable synthetic reference artifacts only. Never maps to live jobs.
    references = {
        "dynamic_demo": "12-week network benchmark",
        "dynamic_small": "4-week small benchmark"
    }

    def reference_directory(id):
        if id not in references:
            raise HTTPException(404, "Reference scenario not found")
        directory = settings.reference_dir / id
        if not directory.is_dir() or directory.is_symlink():
            raise HTTPException(404, "Reference data unavailable")
        return directory

    @app.get("/api/v1/references")
    def reference_list():
        items = []
        for id, name in references.items():
            try:
                directory = reference_directory(id)
                manifest = json.loads(
                    allowed_file(directory, "run_manifest.json").read_text())
                items.append({
                    "id": id,
                    "name": name,
                    "config": manifest["config"],
                    "files": available_files(directory)
                })
            except (HTTPException, FileNotFoundError, ValueError, KeyError):
                continue
        return items

    @app.get("/api/v1/references/{id}/files/{filename}")
    def reference_download(id: str, filename: str):
        try:
            path = allowed_file(reference_directory(id), filename)
        except FileNotFoundError:
            raise HTTPException(404, "Reference file not found")
        return FileResponse(path, filename=filename)

    return app


app = create_app()
