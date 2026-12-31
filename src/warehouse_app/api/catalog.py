"""Shared read-only catalog with dynamic directory discovery and optional showcase filtering."""
import json
import os
import re
from pathlib import Path
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from .schemas import DynamicConfig, NetworkConfig, IndependentConfig, StrategyStudyConfig
from ..result_service import available_files, allowed_file
from ..settings import parse_showcase_ids

REF_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}\Z")

DEFAULT_NAMES = {
    "strategy_study": "Six-strategy matched benchmark",
    "dynamic_demo": "12-week network benchmark",
    "dynamic_small": "4-week small benchmark",
}

SCENARIOS = {
    "strategy_study_small": (
        "Six-strategy quick benchmark (6 SKUs)",
        StrategyStudyConfig(n_skus=6, weeks=4, capacities=[80, 100, 120], time_limit=2.0, mip_gap=0.05, relax_future=True),
    ),
    "strategy_study_30": (
        "Six-strategy benchmark (30 SKUs)",
        StrategyStudyConfig(n_skus=30, weeks=12, capacities=[80, 100, 120], time_limit=5.0, mip_gap=0.05, relax_future=True),
    ),
    "dynamic_small": (
        "Small rolling horizon",
        DynamicConfig(n_skus=6, n_dcs=2, n_regions=2, weeks=4, horizons=[1, 4], time_limit=2, mip_gap=.02),
    ),
    "dynamic_demo": (
        "12-week network replay",
        DynamicConfig(n_skus=30, n_dcs=3, n_regions=5, weeks=12, horizons=[1, 4], time_limit=2),
    ),
    "network_small": (
        "Joint network",
        NetworkConfig(n_skus=8, n_dcs=2, n_regions=3, weeks=12, time_limit=5, mip_gap=0),
    ),
    "independent_small": (
        "Independent DC",
        IndependentConfig(n_skus=20, n_dcs=1, weeks=12, time_limit=5, mip_gap=0),
    ),
}


def _prettify_id(ref_id: str) -> str:
    if ref_id in DEFAULT_NAMES:
        return DEFAULT_NAMES[ref_id]
    return ref_id.replace("_", " ").replace("-", " ").strip().capitalize()


def _load_showcase_manifest(reference_dir: Path):
    """Read optional reference_dir/showcase.json defining curated IDs and optional labels."""
    path = reference_dir / "showcase.json"
    if not path.is_file() or path.is_symlink():
        return None
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(raw, list):
        return None
    ordered = []
    labels = {}
    for entry in raw:
        if isinstance(entry, str) and REF_ID.fullmatch(entry):
            if entry not in ordered:
                ordered.append(entry)
        elif isinstance(entry, dict) and isinstance(entry.get("id"), str) and REF_ID.fullmatch(entry["id"]):
            ref_id = entry["id"]
            if ref_id not in ordered:
                ordered.append(ref_id)
            if isinstance(entry.get("name"), str) and entry["name"].strip():
                labels[ref_id] = entry["name"].strip()
    return (tuple(ordered), labels) if ordered else None


def _resolve_filter(reference_dir: Path, showcase_ids):
    """Determine (allowed_ids_tuple_or_None, custom_labels_dict).

    Priority:
      1. Explicit showcase_ids argument ('*' means all; tuple filters to those IDs)
      2. WAREHOUSE_SHOWCASE_IDS environment variable (when showcase_ids is None)
      3. Optional reference_dir/showcase.json
      4. None -> auto-discover every valid run directory under reference_dir
    """
    effective = showcase_ids if showcase_ids is not None else parse_showcase_ids(os.getenv("WAREHOUSE_SHOWCASE_IDS"))
    manifest = _load_showcase_manifest(reference_dir)
    labels = manifest[1] if manifest is not None else {}
    if effective == "*":
        return None, labels
    if effective is not None:
        valid = tuple(i for i in effective if REF_ID.fullmatch(i))
        return valid, labels
    if manifest is not None:
        return manifest[0], labels
    return None, {}


def _inspect_reference(reference_dir: Path, ref_id: str, labels: dict):
    """Validate and load metadata for one reference directory, or return None."""
    if not REF_ID.fullmatch(ref_id):
        return None
    directory = reference_dir / ref_id
    if not directory.is_dir() or directory.is_symlink():
        return None
    if directory.resolve().parent != reference_dir.resolve():
        return None
    try:
        manifest_path = allowed_file(directory, "run_manifest.json")
        comp_path = allowed_file(directory, "comparison.csv")
        if comp_path.stat().st_size < 2:
            return None
        manifest = json.loads(manifest_path.read_text())
        cfg = manifest.get("config")
        if not isinstance(cfg, dict):
            return None
    except (FileNotFoundError, OSError, ValueError):
        return None
    name = labels.get(ref_id) or (manifest.get("name") if isinstance(manifest.get("name"), str) else None) or _prettify_id(ref_id)
    return {
        "id": ref_id,
        "name": name,
        "config": cfg,
        "files": available_files(directory),
        "_mtime": manifest_path.stat().st_mtime,
    }


def discover_references(reference_dir: Path, showcase_ids=None):
    """Discover valid reference benchmarks under reference_dir, respecting showcase filters."""
    reference_dir = Path(reference_dir).resolve()
    if not reference_dir.is_dir():
        return []
    allowed_ids, labels = _resolve_filter(reference_dir, showcase_ids)
    items = []
    if allowed_ids is not None:
        for ref_id in allowed_ids:
            rec = _inspect_reference(reference_dir, ref_id, labels)
            if rec is not None:
                items.append(rec)
    else:
        for entry in reference_dir.iterdir():
            if not entry.is_dir() or entry.is_symlink():
                continue
            rec = _inspect_reference(reference_dir, entry.name, labels)
            if rec is not None:
                items.append(rec)
        # Put curated defaults first when present, then newest local runs first.
        priority = {k: i for i, k in enumerate(("strategy_study", "dynamic_demo", "dynamic_small"))}
        items.sort(key=lambda r: (0 if r["id"] in priority else 1, priority.get(r["id"], 0), -r["_mtime"], r["id"]))
    for rec in items:
        rec.pop("_mtime", None)
    return items


def catalog_router(reference_dir: Path, showcase_ids=None):
    reference_dir = Path(reference_dir).resolve()
    router = APIRouter()

    @router.get("/api/v1/scenarios")
    def scenarios():
        return [{"id": id, "name": name, "config": cfg.model_dump()} for id, (name, cfg) in SCENARIOS.items()]

    @router.get("/api/v1/scenarios/{id}")
    def scenario(id: str):
        if id not in SCENARIOS:
            raise HTTPException(404, "Scenario not found")
        name, cfg = SCENARIOS[id]
        return {"id": id, "name": name, "config": cfg.model_dump()}

    def reference_directory(ref_id: str) -> Path:
        if not REF_ID.fullmatch(ref_id):
            raise HTTPException(404, "Reference scenario not found")
        allowed_ids, labels = _resolve_filter(reference_dir, showcase_ids)
        if allowed_ids is not None and ref_id not in allowed_ids:
            raise HTTPException(404, "Reference scenario not found")
        rec = _inspect_reference(reference_dir, ref_id, labels)
        if rec is None:
            raise HTTPException(404, "Reference data unavailable")
        return reference_dir / ref_id

    @router.get("/api/v1/references")
    def reference_list():
        return discover_references(reference_dir, showcase_ids=showcase_ids)

    @router.get("/api/v1/references/{id}/files/{filename}")
    def reference_download(id: str, filename: str):
        try:
            path = allowed_file(reference_directory(id), filename)
        except FileNotFoundError:
            raise HTTPException(404, "Reference file not found")
        return FileResponse(path, filename=filename)

    return router
