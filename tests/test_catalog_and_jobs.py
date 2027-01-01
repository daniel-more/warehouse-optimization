"""Tests for dynamic scenario discovery, showcase filtering, strategy_study live jobs, and progress."""
import json
from pathlib import Path
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from warehouse_app.api.main import create_app
from warehouse_app.api.public import create_public_app
from warehouse_app.settings import Settings
from warehouse_app.worker import run_worker
from warehouse_dashboard.client import MemoryDataset


def _make_ref(root: Path, ref_id: str, mode: str = "dynamic", name: str | None = None):
    d = root / ref_id
    d.mkdir(parents=True, exist_ok=True)
    manifest = {"config": {"mode": mode, "n_skus": 6, "weeks": 4}}
    if name:
        manifest["name"] = name
    (d / "run_manifest.json").write_text(json.dumps(manifest))
    (d / "comparison.csv").write_text("method,objective,fill_rate,unmet\ngreedy,100,0.9,5\n")
    (d / "solver_diagnostics.csv").write_text("method,week,stage,source,seconds\ngreedy,1,planning,greedy,0.0\n")
    if mode == "strategy_study":
        (d / "sensitivity.csv").write_text("method,objective,fill_rate,unmet,capacity_pct\nS02_greedy,100,0.9,5,100\n")
    return d


def test_dynamic_reference_discovery_refreshes_live_without_restart(tmp_path):
    ref_root = tmp_path / "results"
    _make_ref(ref_root, "run_alpha", name="Alpha Run")
    # Incomplete directory (no run_manifest.json) must be ignored cleanly.
    (ref_root / "incomplete_run").mkdir(parents=True)
    (ref_root / "incomplete_run" / "comparison.csv").write_text("method,objective\n")

    with TestClient(create_app(Settings(data_dir=tmp_path / "data", reference_dir=ref_root, showcase_ids="*"))) as c:
        first = c.get("/api/v1/references").json()
        assert [r["id"] for r in first] == ["run_alpha"]
        assert first[0]["name"] == "Alpha Run"

        # Add a second scenario while the API is already running; next request sees it immediately.
        _make_ref(ref_root, "run_beta", mode="strategy_study")
        second = c.get("/api/v1/references").json()
        assert {r["id"] for r in second} == {"run_alpha", "run_beta"}
        assert c.get("/api/v1/references/run_beta/files/sensitivity.csv").status_code == 200
        assert c.get("/api/v1/references/incomplete_run/files/comparison.csv").status_code == 404


def test_showcase_filtering_via_ids_and_showcase_json(tmp_path):
    ref_root = tmp_path / "results"
    _make_ref(ref_root, "run_a")
    _make_ref(ref_root, "run_b", mode="strategy_study")

    # 1. Explicit showcase_ids allowlist restricts catalog and downloads.
    with TestClient(create_public_app(ref_root, showcase_ids=("run_b",))) as pub:
        assert pub.get("/health").status_code == 200
        assert pub.get("/health").json()["references"] == 1
        assert [r["id"] for r in pub.get("/api/v1/references").json()] == ["run_b"]
        assert pub.get("/api/v1/references/run_a/files/comparison.csv").status_code == 404

    # Missing configured showcase ID triggers 503 readiness failure.
    with TestClient(create_public_app(ref_root, showcase_ids=("run_b", "missing_id"))) as pub:
        assert pub.get("/health").status_code == 503

    # 2. showcase.json file controls order and custom display titles.
    (ref_root / "showcase.json").write_text(json.dumps([
        {"id": "run_b", "name": "Featured Six-Strategy Demo"},
    ]))
    with TestClient(create_public_app(ref_root)) as pub:
        refs = pub.get("/api/v1/references").json()
        assert len(refs) == 1
        assert refs[0]["id"] == "run_b"
        assert refs[0]["name"] == "Featured Six-Strategy Demo"

    # 3. showcase_ids="*" overrides showcase.json to show all local runs.
    with TestClient(create_app(Settings(data_dir=tmp_path / "data", reference_dir=ref_root, showcase_ids="*"))) as local:
        assert {r["id"] for r in local.get("/api/v1/references").json()} == {"run_a", "run_b"}


def test_strategy_study_live_job_worker_and_progress(tmp_path):
    key = "live-test-key"
    settings = Settings(data_dir=tmp_path / "data", reference_dir=tmp_path / "refs", api_key=key)
    headers = {"X-API-Key": key}
    with TestClient(create_app(settings)) as c:
        payload = {
            "name": "Quick Strategy Study",
            "config": {
                "mode": "strategy_study",
                "n_skus": 4,
                "weeks": 2,
                "seed": 7,
                "capacities": [100],
                "time_limit": 0.5,
                "mip_gap": 0.05,
                "relax_future": True,
            },
        }
        submitted = c.post("/api/v1/jobs", json=payload, headers=headers)
        assert submitted.status_code == 202, submitted.text
        job_id = submitted.json()["id"]

        # Progress before worker execution
        p0 = c.get(f"/api/v1/jobs/{job_id}/progress", headers=headers)
        assert p0.status_code == 200
        assert p0.json()["status"] == "queued"

        # Execute once with real worker subprocess
        run_worker(settings, once=True)

        p1 = c.get(f"/api/v1/jobs/{job_id}/progress", headers=headers)
        assert p1.status_code == 200
        prog = p1.json()
        assert prog["status"] == "completed"
        assert prog["runtime_seconds"] is not None
        assert len(prog["log_tail"]) > 0

        files = c.get(f"/api/v1/jobs/{job_id}/files", headers=headers).json()
        assert {"comparison.csv", "sensitivity.csv", "solver_diagnostics.csv", "run_manifest.json"} <= set(files)
        comp = c.get(f"/api/v1/jobs/{job_id}/results", headers=headers).json()
        assert len(comp) == 6


def test_memory_dataset_adapter_for_guest_results():
    df = pd.DataFrame([{"method": "S02_greedy", "objective": 100.0, "fill_rate": 0.9, "unmet": 5.0}])
    ds = MemoryDataset(id="guest-80", name="Guest 80%", config={"n_skus": 6}, tables={"comparison.csv": df})
    assert ds.files == ("comparison.csv",)
    assert ds.table("comparison.csv").equals(df)
    assert ds.table("missing.csv") is None
    assert b"S02_greedy" in ds.bytes("comparison.csv")
    with pytest.raises(ValueError):
        ds.bytes("missing.csv")
