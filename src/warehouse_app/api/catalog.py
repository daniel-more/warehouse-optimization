"""Shared read-only catalog; no job-store or solver imports."""
import json
from pathlib import Path
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from .schemas import DynamicConfig, NetworkConfig, IndependentConfig
from ..result_service import available_files, allowed_file

SCENARIOS={
    "dynamic_small": ("Small rolling horizon",DynamicConfig(n_skus=6,n_dcs=2,n_regions=2,weeks=4,horizons=[1,4],time_limit=2,mip_gap=.02)),
    "dynamic_demo": ("12-week network replay",DynamicConfig(n_skus=30,n_dcs=3,n_regions=5,weeks=12,horizons=[1,4],time_limit=2)),
    "network_small": ("Joint network",NetworkConfig(n_skus=8,n_dcs=2,n_regions=3,weeks=12,time_limit=5,mip_gap=0)),
    "independent_small": ("Independent DC",IndependentConfig(n_skus=20,n_dcs=1,weeks=12,time_limit=5,mip_gap=0)),
}


def catalog_router(reference_dir: Path):
    router=APIRouter()
    @router.get("/api/v1/scenarios")
    def scenarios():
        return [{"id":id,"name":name,"config":cfg.model_dump()} for id,(name,cfg) in SCENARIOS.items()]
    @router.get("/api/v1/scenarios/{id}")
    def scenario(id: str):
        if id not in SCENARIOS:raise HTTPException(404,"Scenario not found")
        name,cfg=SCENARIOS[id];return {"id":id,"name":name,"config":cfg.model_dump()}
    # Public, immutable synthetic reference artifacts only. Never maps to live jobs.
    references={"dynamic_demo":"12-week network benchmark","dynamic_small":"4-week small benchmark","strategy_study":"Six-strategy matched benchmark"}
    def reference_directory(id):
        if id not in references:raise HTTPException(404,"Reference scenario not found")
        directory=reference_dir/id
        if not directory.is_dir() or directory.is_symlink():raise HTTPException(404,"Reference data unavailable")
        return directory
    @router.get("/api/v1/references")
    def reference_list():
        items=[]
        for id,name in references.items():
            try:
                directory=reference_directory(id)
                manifest=json.loads(allowed_file(directory,"run_manifest.json").read_text())
                items.append({"id":id,"name":name,"config":manifest["config"],"files":available_files(directory)})
            except (HTTPException,FileNotFoundError,ValueError,KeyError):continue
        return items
    @router.get("/api/v1/references/{id}/files/{filename}")
    def reference_download(id:str,filename:str):
        try:path=allowed_file(reference_directory(id),filename)
        except FileNotFoundError:raise HTTPException(404,"Reference file not found")
        return FileResponse(path,filename=filename)
    return router
