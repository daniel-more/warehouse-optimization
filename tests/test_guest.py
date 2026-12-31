from threading import Event
import time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from warehouse_app.api.guest import create_guest_app,run_guest
from warehouse_app.api.public import create_public_app

PASSWORD="a-long-guest-secret"
def login(c):return {"Authorization":"Bearer "+c.post("/login",json={"password":PASSWORD}).json()["token"]}
def test_guest_disabled_and_auth():
    with TestClient(create_guest_app("")) as c:
        assert not c.get("/health").json()["enabled"]
        assert c.post("/login",json={"password":PASSWORD}).status_code==503
    with TestClient(create_guest_app(PASSWORD)) as c:
        assert c.post("/run",json={"capacity_pct":100}).status_code==401
        assert c.get("/status").status_code==401
        assert c.get("/api/v1/jobs").status_code==404
        for _ in range(5): assert c.post("/login",json={"password":"wrong"}).status_code==401
        assert c.post("/login",json={"password":PASSWORD}).status_code==429

def test_guest_isolation_concurrency_and_fixed_inputs():
    started=Event(); release=Event()
    def runner(pct):started.set();release.wait(5);return {"comparison":[{"capacity_pct":pct}]}
    with TestClient(create_guest_app(PASSWORD,runner)) as c:
        a=login(c);b=login(c)
        assert c.post("/run",headers=a,json={"capacity_pct":100,"n_skus":5000}).status_code==422
        assert c.post("/run",headers=a,json={"capacity_pct":999}).status_code==422
        assert c.post("/run",headers=a,json={"capacity_pct":100}).status_code==202
        assert started.wait(2)
        assert c.post("/run",headers=b,json={"capacity_pct":80}).status_code==429
        assert c.get("/status",headers=b).json()=={"job":None}
        release.set()
        for _ in range(100):
            job=c.get("/status",headers=a).json()["job"]
            if job["status"]=="completed":break
            time.sleep(.02)
        assert job["result"]["comparison"][0]["capacity_pct"]==100
        assert c.post("/run",headers=a,json={"capacity_pct":120}).status_code==429
        assert c.post("/logout",headers=a).status_code==200
        assert c.get("/status",headers=a).status_code==401

def test_guest_session_expiry():
    now=[0.]
    with TestClient(create_guest_app(PASSWORD,clock=lambda:now[0])) as c:
        a=login(c);now[0]=7201
        assert c.get("/status",headers=a).status_code==401

def test_readiness_rejects_missing_reference_data(tmp_path):
    with TestClient(create_public_app(tmp_path)) as c:assert c.get("/health").status_code==503

def test_real_guest_subprocess():
    r=run_guest(80)
    assert len(r["comparison"])==6
    assert len(r["weekly"])==24

def test_guest_dashboard_flow(monkeypatch):
    import requests
    from streamlit.testing.v1 import AppTest
    from warehouse_dashboard import strategy_views
    root=Path(__file__).resolve().parents[1]
    row={"method":"S02_greedy","objective":100,"direct_cost":80,"shortage_cost":20,"fill_rate":.9,"unmet":10}
    with TestClient(create_guest_app(PASSWORD,lambda pct:{"comparison":[row],"weekly":[],"solver_diagnostics":[]})) as g, TestClient(create_public_app(root/"results")) as p:
        def fake(method,url,**kwargs):
            c,path=(g,url.split("http://guest",1)[1]) if url.startswith("http://guest") else (p,url.split("http://catalog",1)[1])
            resp=c.request(method,path,headers=kwargs.get("headers"),json=kwargs.get("json"))
            r=requests.Response();r.status_code=resp.status_code;r._content=resp.content;return r
        monkeypatch.setattr("warehouse_dashboard.client.requests.request",fake)
        monkeypatch.setenv("WAREHOUSE_DASHBOARD_MODE","public")
        monkeypatch.setenv("WAREHOUSE_API_URL","http://catalog")
        monkeypatch.setenv("WAREHOUSE_GUEST_API_URL","http://guest")
        at=AppTest.from_file(str(root/"src/warehouse_dashboard/app.py"),default_timeout=25).run()
        at.sidebar.radio[0].set_value("Guest experiments").run()
        assert not at.exception
        assert not any(b.label=="Run six strategies" for b in at.button)
        next(t for t in at.text_input if t.label=="Guest password").set_value(PASSWORD)
        next(b for b in at.button if b.label=="Guest sign in").click().run()
        assert not at.exception
        next(b for b in at.button if b.label=="Run six strategies").click().run()
        assert not at.exception
        for _ in range(10):
            if any(m.label=="Lowest modeled objective" for m in at.metric):break
            at.run()
        assert any(m.label=="Lowest modeled objective" for m in at.metric)
        next(b for b in at.button if b.label=="Guest sign out").click().run()
        assert not at.exception
        assert any(t.label=="Guest password" for t in at.text_input)
