"""Reference endpoints and Streamlit workflows; test with real API responses."""
import os
from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from warehouse_app.api.main import create_app
from warehouse_app.settings import Settings
from warehouse_dashboard.client import (
    APIError,
    Client,
    check_password,
    operator_enabled,
)

ROOT = Path(__file__).resolve().parents[1]
KEY = "test-api-key"
PASSWORD = "test-dashboard-password"


@pytest.fixture
def api(tmp_path):
    with TestClient(
            create_app(
                Settings(data_dir=tmp_path,
                         reference_dir=ROOT / "results",
                         api_key=KEY))) as c:
        yield c


def test_public_references_are_separate_from_live_jobs(api):
    r = api.get("/api/v1/references")
    assert r.status_code == 200
    assert {j["id"] for j in r.json()} == {"dynamic_small", "dynamic_demo"}
    assert "objective" in api.get(
        "/api/v1/references/dynamic_demo/files/comparison.csv").text
    assert api.get(
        "/api/v1/references/unknown/files/comparison.csv").status_code == 404
    assert api.get("/api/v1/references/dynamic_demo/files/jobs.sqlite3"
                   ).status_code == 404
    assert api.get("/api/v1/jobs").status_code == 401
    assert api.post("/api/v1/jobs",
                    json={
                        "name": "Unauthorized",
                        "config": {
                            "mode": "dynamic"
                        }
                    }).status_code == 401


def test_operator_auth():
    assert not operator_enabled("", "secret")
    assert not operator_enabled(PASSWORD, "")
    assert not check_password("wrong", PASSWORD, KEY)
    assert check_password(PASSWORD, PASSWORD, KEY)


@pytest.fixture
def app_http(monkeypatch, api):
    calls = []

    def call(method, url, **kwargs):
        path = url.split("http://test.local", 1)[1]
        calls.append((method, path, kwargs.get("headers", {})))
        response = api.request(method,
                               path,
                               headers=kwargs.get("headers"),
                               json=kwargs.get("json"))
        res = requests.Response()
        res.status_code = response.status_code
        res._content = response.content
        return res

    monkeypatch.setattr("warehouse_dashboard.client.requests.request", call)
    monkeypatch.setenv("WAREHOUSE_API_URL", "http://test.local")
    monkeypatch.setenv("WAREHOUSE_API_KEY", KEY)
    monkeypatch.setenv("WAREHOUSE_DASHBOARD_PASSWORD", PASSWORD)
    return calls


def test_dashboard_public_pages(app_http):
    at = AppTest.from_file(str(ROOT / "src/warehouse_dashboard/app.py"),
                           default_timeout=25).run()
    assert not at.exception, at.exception
    assert len(at.metric) >= 4
    for page in [
            "Network allocation", "Inventory dynamics", "Solver diagnostics",
            "Scenario configuration", "Experiment history"
    ]:
        at.sidebar.radio[0].set_value(page).run()
        assert not at.exception, (page, at.exception)
    assert not any("/jobs" in path for _, path, _ in app_http)
    assert all("X-API-Key" not in headers for _, _, headers in app_http)


def test_dashboard_preview_and_operator_submission(app_http):
    at = AppTest.from_file(str(ROOT / "src/warehouse_dashboard/app.py"),
                           default_timeout=25).run()
    at.sidebar.radio[0].set_value("Scenario configuration").run()
    assert not at.exception
    next(b for b in at.button
         if b.label == "Preview configuration").click().run()
    assert not any(method == "POST" for method, _, _ in app_http)
    next(t for t in at.text_input
         if t.label == "Dashboard password").set_value(PASSWORD)
    next(b for b in at.button if b.label == "Sign in").click().run()
    assert not at.exception, at.exception
    next(b for b in at.button
         if b.label == "Submit optimization").click().run()
    assert not at.exception, at.exception
    assert any(method == "POST" and path == "/api/v1/jobs"
               and headers.get("X-API-Key") == KEY
               for method, path, headers in app_http)
    at.sidebar.radio[0].set_value("Experiment history").run()
    assert not at.exception, at.exception
    next(b for b in at.button
         if b.label == "Request cancellation").click().run()
    assert any(method == "POST" and path.endswith("/cancel")
               for method, path, _ in app_http)
    assert not at.exception, at.exception
    next(b for b in at.button if b.label == "Sign out").click().run()
    assert not at.exception, at.exception
