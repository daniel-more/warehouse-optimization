"""Public reference service: deliberately no jobs, database, solver or credentials."""
import os
from pathlib import Path
from fastapi import FastAPI
from .catalog import catalog_router

def create_public_app(reference_dir=None):
    root=Path(reference_dir or os.getenv("WAREHOUSE_REFERENCE_DIR","results")).resolve()
    app=FastAPI(title="Synthetic reference catalog",version="0.6.0",
                docs_url=None,redoc_url=None,openapi_url=None)
    app.include_router(catalog_router(root))
    @app.get("/health")
    def health():
        return {"status":"ok","version":"0.6.0","mode":"public-reference"}
    return app

app=create_public_app()
