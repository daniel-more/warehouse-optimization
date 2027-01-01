"""Public deployment boundary and regression checks."""
from pathlib import Path
import pytest
import yaml
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest
from warehouse_app.api.public import create_public_app
from warehouse_dashboard.client import Client, APIError
import requests

ROOT=Path(__file__).resolve().parents[1]

@pytest.fixture
def public_api():
    with TestClient(create_public_app(ROOT/"results",showcase_ids=("dynamic_demo","dynamic_small","strategy_study"))) as api:
        yield api

def test_public_catalog_has_no_live_job_routes(public_api):
    assert public_api.get("/health").json()["mode"]=="public-reference"
    assert len(public_api.get("/api/v1/scenarios").json())==6
    assert {r["id"] for r in public_api.get("/api/v1/references").json()}=={"dynamic_demo","dynamic_small","strategy_study"}
    assert "objective" in public_api.get("/api/v1/references/dynamic_small/files/comparison.csv").text
    for path in ["/docs","/openapi.json","/api/v1/jobs","/api/v1/jobs/123",
                 "/api/v1/jobs/123/files/comparison.csv","/api/v1/references/live/files/comparison.csv",
                 "/api/v1/references/dynamic_demo/files/jobs.sqlite3",
                 "/api/v1/references/dynamic_demo/files/%2e%2e%2fconfig.csv"]:
        assert public_api.get(path).status_code==404
    for path in ["/api/v1/jobs","/api/v1/jobs/123/cancel"]:
        assert public_api.post(path,headers={"X-API-Key":"any"},json={}).status_code==404
    assert public_api.post("/api/v1/references",json={}).status_code==405

def test_public_client_denies_jobs_even_with_injected_key(monkeypatch):
    monkeypatch.setenv("WAREHOUSE_DASHBOARD_MODE","public")
    monkeypatch.setenv("WAREHOUSE_API_KEY","injected")
    c=Client(key="explicit")
    assert c.public and c.key==""
    def unexpected(*args,**kwargs): pytest.fail("HTTP should not be called")
    monkeypatch.setattr("warehouse_dashboard.client.requests.request",unexpected)
    for fn in [c.jobs,lambda:c.submit("job",{}),lambda:c.cancel("job"),
               lambda:c.file("job","job","comparison.csv"),
               lambda:c.request("/api/v1/jobs"),lambda:c.request("/api/v1/references","POST")]:
        with pytest.raises(APIError):fn()

def test_public_dashboard_has_no_operator_workflow(monkeypatch,public_api):
    monkeypatch.setenv("WAREHOUSE_DASHBOARD_MODE","public")
    monkeypatch.setenv("WAREHOUSE_API_KEY","injected")
    monkeypatch.setenv("WAREHOUSE_DASHBOARD_PASSWORD","injected-password")
    monkeypatch.setenv("WAREHOUSE_API_URL","http://test.local")
    calls=[]
    def call(method,url,**kwargs):
        path=url.split("http://test.local",1)[1]
        calls.append((method,path,kwargs.get("headers",{})))
        response=public_api.request(method,path,headers=kwargs.get("headers"),json=kwargs.get("json"))
        res=requests.Response();res.status_code=response.status_code;res._content=response.content
        return res
    monkeypatch.setattr("warehouse_dashboard.client.requests.request",call)
    at=AppTest.from_file(str(ROOT/"src/warehouse_dashboard/app.py"),default_timeout=25).run()
    assert not at.exception,at.exception
    assert "Experiment history" not in at.sidebar.radio[0].options
    assert not any(t.label=="Dashboard password" for t in at.text_input)
    bench=next(s for s in at.sidebar.selectbox if s.label=="Benchmark")
    bench.select_index(bench.options.index("Six-strategy matched benchmark")).run()
    assert not at.exception,at.exception
    assert len(at.tabs)==2
    for page in ["Overview","Network allocation","Inventory dynamics","Solver diagnostics","Scenario configuration"]:
        at.sidebar.radio[0].set_value(page).run()
        assert not at.exception,(page,at.exception)
    next(b for b in at.button if b.label=="Preview configuration").click().run()
    assert not at.exception
    assert not any(b.label=="Submit optimization" for b in at.button)
    assert all(method=="GET" and "/jobs" not in path and "X-API-Key" not in headers for method,path,headers in calls)

def test_compose_deployment_boundary():
    base=yaml.safe_load((ROOT/"docker-compose.yml").read_text())
    overlay=yaml.safe_load((ROOT/"docker-compose.public.yml").read_text())
    assert base["name"]=="warehouse-optimizer"
    assert "warehouse-data" in base["volumes"]
    assert set(overlay["services"])=={"public-api","public-dashboard","guest-api"}
    a=overlay["services"]["public-api"];d=overlay["services"]["public-dashboard"]
    assert a["networks"]==["public-demo"] and d["networks"]==["public-demo","guest-demo"]
    g=overlay["services"]["guest-api"]
    assert g["networks"]==["guest-demo"] and not g.get("ports")
    assert g.get("volumes")==["guest-data:/app/guest_data"]
    assert "guest-data" in overlay.get("volumes",{})
    assert all("warehouse-data" not in v for v in g.get("volumes",[]))
    assert all("guest-data" not in v for s in base["services"].values() for v in s.get("volumes",[]))
    assert overlay["networks"]["guest-demo"]["internal"]
    assert set(g["environment"])=={"WAREHOUSE_GUEST_PASSWORD","WAREHOUSE_GUEST_DB"}
    assert "WAREHOUSE_GUEST_PASSWORD" not in d["environment"] and "WAREHOUSE_GUEST_DB" not in d["environment"]
    assert all("public-demo" not in s.get("networks",[]) for s in base["services"].values())
    assert not a.get("ports") and not d.get("volumes")
    assert all(v.endswith(":ro") and "warehouse-data" not in v for v in a.get("volumes",[]))
    assert a["read_only"] is True
    assert d["ports"]==["127.0.0.1:${WAREHOUSE_PUBLIC_DASHBOARD_PORT:-8502}:8501"]
    assert d["environment"]["WAREHOUSE_DASHBOARD_MODE"]=="public"
    assert d["environment"]["WAREHOUSE_API_KEY"]==d["environment"]["WAREHOUSE_DASHBOARD_PASSWORD"]==""
    assert all(p.startswith("127.0.0.1:") for s in base["services"].values() for p in s.get("ports",[]))
    dockerfile=(ROOT/"Dockerfile.public").read_text()
    assert "warehouse_app.api.public:app" in dockerfile
    assert "warehouse_optimizer" not in dockerfile and "COPY src " not in dockerfile

def test_nginx_templates_only_proxy_public_dashboard():
    bootstrap=(ROOT/"deploy/nginx/bootstrap.conf.template").read_text()
    tls=(ROOT/"deploy/nginx/https.conf.template").read_text()
    assert "proxy_pass" not in bootstrap
    assert tls.count("proxy_pass")==1
    assert "proxy_pass http://127.0.0.1:__PORT__;" in tls
    assert "location ^~ /api/ { return 404; }" in tls
    assert "proxy_set_header Upgrade $http_upgrade;" in tls
    assert "ssl_protocols TLSv1.2 TLSv1.3;" in tls
