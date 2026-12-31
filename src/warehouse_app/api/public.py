"""Public reference service: deliberately no jobs, database, solver or credentials."""
import os
from pathlib import Path
from fastapi import FastAPI, HTTPException

from .catalog import catalog_router, discover_references
from ..result_service import allowed_file
from ..settings import parse_showcase_ids


def create_public_app(reference_dir=None, showcase_ids=None):
    root = Path(reference_dir or os.getenv("WAREHOUSE_REFERENCE_DIR", "results")).resolve()
    effective_showcase = showcase_ids if showcase_ids is not None else parse_showcase_ids(
        os.getenv("WAREHOUSE_SHOWCASE_IDS"))
    app = FastAPI(
        title="Synthetic reference catalog",
        version="0.7.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.include_router(catalog_router(root, showcase_ids=effective_showcase))

    @app.get("/health")
    def health():
        refs = discover_references(root, showcase_ids=effective_showcase)
        if not refs:
            raise HTTPException(503, "Reference benchmark unavailable")
        if isinstance(effective_showcase, tuple) and len(refs) < len(effective_showcase):
            raise HTTPException(503, "Configured showcase benchmark missing")
        for ref in refs:
            directory = root / ref["id"]
            try:
                for name in ("comparison.csv", "solver_diagnostics.csv"):
                    if allowed_file(directory, name).stat().st_size < 2:
                        raise ValueError("empty benchmark")
                if ref["config"].get("mode") == "strategy_study":
                    allowed_file(directory, "sensitivity.csv")
            except (FileNotFoundError, ValueError):
                raise HTTPException(503, "Reference benchmark unavailable")
        return {"status": "ok", "version": "0.7.0", "mode": "public-reference", "references": len(refs)}

    return app


app = create_public_app()
