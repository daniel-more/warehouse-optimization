"""Public reference service: deliberately no jobs, database, solver or credentials."""
import os
from pathlib import Path
from fastapi import FastAPI
from .catalog import catalog_router
from ..result_service import allowed_file
import json
from fastapi import HTTPException

def create_public_app(reference_dir=None):
    root=Path(reference_dir or os.getenv("WAREHOUSE_REFERENCE_DIR","results")).resolve()
    app=FastAPI(title="Synthetic reference catalog",version="0.7.0",
                docs_url=None,redoc_url=None,openapi_url=None)
    app.include_router(catalog_router(root))
    @app.get("/health")
    def health():
        # Readiness checks validate required files, not just HTTP process liveness.
        for id in ("dynamic_demo","dynamic_small","strategy_study"):
            try:
                directory=root/id
                manifest=json.loads(allowed_file(directory,"run_manifest.json").read_text())
                if not manifest.get("config"):raise ValueError("missing config")
                for name in ("comparison.csv","weekly.csv","solver_diagnostics.csv"):
                    if allowed_file(directory,name).stat().st_size<2:raise ValueError("empty benchmark")
                if id=="strategy_study":allowed_file(directory,"sensitivity.csv")
            except (FileNotFoundError,ValueError,KeyError):
                raise HTTPException(503,"Reference benchmark unavailable")
        return {"status":"ok","version":"0.7.0","mode":"public-reference"}
    return app

app=create_public_app()
