from datetime import datetime, timedelta, timezone
from threading import Event
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from warehouse_app.api.guest import create_guest_app, run_guest
from warehouse_app.api.public import create_public_app
from warehouse_app.guest_invites import InviteStore, main as invites_cli

PASSWORD = "a-long-guest-secret"


def login(client, secret=PASSWORD, field="code"):
    resp = client.post("/login", json={field: secret})
    assert resp.status_code == 200, resp.text
    return {"Authorization": "Bearer " + resp.json()["token"]}


def test_guest_disabled_and_auth():
    with TestClient(create_guest_app("", invite_db="")) as c:
        health = c.get("/health").json()
        assert not health["enabled"]
        assert not health["invite_codes_enabled"]
        assert not health["shared_password_enabled"]
        assert c.post("/login", json={"code": PASSWORD}).status_code == 503
    with TestClient(create_guest_app(PASSWORD, invite_db="")) as c:
        assert c.get("/health").json()["enabled"]
        assert c.post("/run", json={"n_skus": 6, "weeks": 4}).status_code == 401
        assert c.get("/status").status_code == 401
        assert c.get("/api/v1/jobs").status_code == 404
        assert c.post("/login", json={}).status_code == 422
        assert c.post("/login", json={"code": "a", "password": "b"}).status_code == 422
        # Legacy {"password": ...} payload still accepted for compatibility
        assert c.post("/login", json={"password": PASSWORD}).status_code == 200
        for _ in range(5):
            assert c.post("/login", json={"code": "wrong"}).status_code == 401
        assert c.post("/login", json={"code": PASSWORD}).status_code == 429


def test_guest_isolation_concurrency_and_bounded_inputs():
    started = Event()
    release = Event()
    seen = []

    def runner(n_skus=6, weeks=4, seed=42, capacity_pct=100):
        seen.append((n_skus, weeks, seed, capacity_pct))
        started.set()
        release.wait(5)
        return {"comparison": [{"n_skus": n_skus, "weeks": weeks, "seed": seed, "capacity_pct": capacity_pct}]}

    with TestClient(create_guest_app(PASSWORD, runner, invite_db="")) as c:
        a = login(c)
        b = login(c)
        # Bounds validation: SKUs 2..10, weeks 2..4, capacity_pct 100 only, no extra keys
        for bad in (
            {"n_skus": 1, "weeks": 4},
            {"n_skus": 11, "weeks": 4},
            {"n_skus": 6, "weeks": 1},
            {"n_skus": 6, "weeks": 5},
            {"n_skus": 6, "weeks": 4, "capacity_pct": 80},
            {"n_skus": 6, "weeks": 4, "capacity_pct": 120},
            {"n_skus": 6, "weeks": 4, "seed": -1},
            {"n_skus": True, "weeks": 4},
            {"n_skus": 6, "weeks": 4, "time_limit": 60},
        ):
            assert c.post("/run", headers=a, json=bad).status_code == 422, bad

        resp = c.post("/run", headers=a, json={"n_skus": 8, "weeks": 3, "seed": 123, "capacity_pct": 100})
        assert resp.status_code == 202
        assert started.wait(2)
        assert c.post("/run", headers=b, json={"n_skus": 4, "weeks": 2}).status_code == 429
        b_status = c.get("/status", headers=b).json()
        assert b_status["job"] is None
        assert b_status["account"]["auth_type"] == "shared"
        release.set()
        for _ in range(100):
            job = c.get("/status", headers=a).json()["job"]
            if job["status"] == "completed":
                break
            time.sleep(0.02)
        assert seen == [(8, 3, 123, 100)]
        assert job["n_skus"] == 8 and job["weeks"] == 3 and job["seed"] == 123 and job["capacity_pct"] == 100
        assert job["result"]["comparison"][0]["n_skus"] == 8
        # Per-session 30s cooldown
        assert c.post("/run", headers=a, json={"n_skus": 4, "weeks": 2}).status_code == 429
        assert c.post("/logout", headers=a).status_code == 200
        assert c.get("/status", headers=a).status_code == 401


def test_guest_session_expiry():
    now = [0.0]
    with TestClient(create_guest_app(PASSWORD, clock=lambda: now[0], invite_db="")) as c:
        a = login(c)
        now[0] = 7201.0
        assert c.get("/status", headers=a).status_code == 401


def test_invite_codes_lifecycle_quota_and_revocation(tmp_path):
    db_path = tmp_path / "invites.sqlite3"
    mono = [0.0]
    wall = [datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)]

    def fake_runner(n_skus=6, weeks=4, seed=42, capacity_pct=100):
        return {"comparison": [{"n_skus": n_skus, "weeks": weeks, "seed": seed, "capacity_pct": capacity_pct}]}

    app = create_guest_app(
        password="",
        runner=fake_runner,
        clock=lambda: mono[0],
        invite_db=db_path,
        now_fn=lambda: wall[0],
    )
    store = InviteStore(db_path, now_fn=lambda: wall[0])

    with TestClient(app) as c:
        # Disabled until an active invite exists
        assert not c.get("/health").json()["enabled"]
        assert c.post("/login", json={"code": "whg_nonexistent"}).status_code == 503

        rec, code = store.create("Reviewer A", max_runs=2, expires_days=7)
        assert rec["status"] == "active"
        assert rec["runs_remaining"] == 2
        # Never store plaintext code in SQLite
        assert code.encode("utf-8") not in db_path.read_bytes()

        health = c.get("/health").json()
        assert health["enabled"] and health["invite_codes_enabled"] and not health["shared_password_enabled"]

        auth_resp = c.post("/login", json={"code": code})
        assert auth_resp.status_code == 200
        auth = auth_resp.json()
        assert auth["label"] == "Reviewer A"
        assert auth["max_runs"] == 2 and auth["runs_remaining"] == 2
        headers = {"Authorization": "Bearer " + auth["token"]}

        # Run 1
        r1 = c.post("/run", headers=headers, json={"n_skus": 5, "weeks": 3, "seed": 7})
        assert r1.status_code == 202
        assert r1.json()["account"]["runs_remaining"] == 1
        for _ in range(100):
            st = c.get("/status", headers=headers).json()
            if st["job"]["status"] == "completed":
                break
            time.sleep(0.01)
        assert st["account"]["runs_used"] == 1 and st["account"]["runs_remaining"] == 1

        # Cooldown rejection must NOT consume quota
        assert c.post("/run", headers=headers, json={"n_skus": 5, "weeks": 3}).status_code == 429
        assert c.get("/status", headers=headers).json()["account"]["runs_remaining"] == 1

        # Advance past 30s cooldown and execute Run 2 (final run)
        mono[0] = 35.0
        r2 = c.post("/run", headers=headers, json={"n_skus": 10, "weeks": 4, "seed": 99})
        assert r2.status_code == 202
        assert r2.json()["account"]["runs_remaining"] == 0
        for _ in range(100):
            st = c.get("/status", headers=headers).json()
            if st["job"]["status"] == "completed":
                break
            time.sleep(0.01)
        # Exhausted session can still inspect its last completed result, and service stays enabled
        assert c.get("/health").json()["enabled"]
        assert st["job"]["n_skus"] == 10
        assert st["account"]["runs_remaining"] == 0

        # Run 3 blocked by quota; new login with exhausted code rejected
        mono[0] = 70.0
        assert c.post("/run", headers=headers, json={"n_skus": 4, "weeks": 2}).status_code == 429
        assert c.post("/login", json={"code": code}).status_code == 401

        # Extending quota re-enables runs without issuing a new code
        updated = store.extend(rec["id"], add_runs=2)
        assert updated["max_runs"] == 4 and updated["runs_remaining"] == 2
        assert c.post("/run", headers=headers, json={"n_skus": 3, "weeks": 2}).status_code == 202
        for _ in range(100):
            st = c.get("/status", headers=headers).json()
            if st["job"]["status"] == "completed":
                break
            time.sleep(0.01)

        # Revocation invalidates active sessions immediately and disables service when no active invites remain
        store.revoke(rec["id"])
        assert not c.get("/health").json()["enabled"]
        assert c.get("/status", headers=headers).status_code == 503


def test_invite_code_expiry(tmp_path):
    db_path = tmp_path / "invites.sqlite3"
    wall = [datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)]
    store = InviteStore(db_path, now_fn=lambda: wall[0])
    _, code_short = store.create("Short Invite", max_runs=5, expires_days=2)
    _, code_long = store.create("Long Invite", max_runs=5, expires_days=30)

    app = create_guest_app(password="", invite_db=db_path, now_fn=lambda: wall[0])
    with TestClient(app) as c:
        headers = login(c, secret=code_short)
        assert c.get("/status", headers=headers).status_code == 200
        # Advance 3 days: short invite expires while long invite stays active
        wall[0] = wall[0] + timedelta(days=3)
        assert c.get("/health").json()["enabled"]
        assert c.get("/status", headers=headers).status_code == 401
        assert c.post("/login", json={"code": code_short}).status_code == 401
        assert c.post("/login", json={"code": code_long}).status_code == 200


def test_guest_invites_cli(tmp_path, capsys):
    db = str(tmp_path / "cli_invites.sqlite3")
    invites_cli(["--db", db, "create", "--label", "Demo Team", "--max-runs", "5", "--expires-days", "7"])
    out = capsys.readouterr().out
    assert "Created invite: inv_" in out
    assert "Code:    whg_" in out
    invite_id = next(ln.split()[-1] for ln in out.splitlines() if ln.startswith("Created invite:"))

    invites_cli(["--db", db, "list"])
    list_out = capsys.readouterr().out
    assert invite_id in list_out and "Demo Team" in list_out and "0/5" in list_out

    invites_cli(["--db", db, "extend", invite_id, "--add-runs", "3", "--expires-days", "14"])
    ext_out = capsys.readouterr().out
    assert "runs=0/8" in ext_out

    invites_cli(["--db", db, "revoke", invite_id])
    rev_out = capsys.readouterr().out
    assert f"Revoked invite {invite_id}" in rev_out

    invites_cli(["--db", db, "list"])
    assert "No invites found." in capsys.readouterr().out

    invites_cli(["--db", db, "list", "--all"])
    all_out = capsys.readouterr().out
    assert invite_id in all_out and "revoked" in all_out


def test_readiness_rejects_missing_reference_data(tmp_path):
    with TestClient(create_public_app(tmp_path)) as c:
        assert c.get("/health").status_code == 503


def test_real_guest_subprocess():
    r = run_guest(n_skus=4, weeks=2, seed=7, capacity_pct=100)
    assert len(r["comparison"]) == 6
    assert len(r["weekly"]) == 12
    assert r["config"]["n_skus"] == 4
    assert r["config"]["weeks"] == 2
    assert r["config"]["seed"] == 7
    assert r["config"]["capacities"] == [100]
    assert r["config"]["relax_future"] is True


def test_guest_dashboard_flow(monkeypatch, tmp_path):
    import requests
    from streamlit.testing.v1 import AppTest

    root = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "ui_invites.sqlite3"
    store = InviteStore(db_path)
    _, invite_code = store.create("Portfolio Reviewer", max_runs=3, expires_days=7)

    submitted_params = []
    row = {"method": "S02_greedy", "objective": 100, "direct_cost": 80, "shortage_cost": 20, "fill_rate": 0.9, "unmet": 10}

    def runner(n_skus=6, weeks=4, seed=42, capacity_pct=100):
        submitted_params.append((n_skus, weeks, seed, capacity_pct))
        return {"comparison": [row], "weekly": [], "solver_diagnostics": []}

    with (
        TestClient(create_guest_app("", runner=runner, invite_db=db_path)) as g,
        TestClient(create_public_app(root / "results")) as p,
    ):
        def fake(method, url, **kwargs):
            c, path = (
                (g, url.split("http://guest", 1)[1])
                if url.startswith("http://guest")
                else (p, url.split("http://catalog", 1)[1])
            )
            resp = c.request(method, path, headers=kwargs.get("headers"), json=kwargs.get("json"))
            r = requests.Response()
            r.status_code = resp.status_code
            r._content = resp.content
            return r

        monkeypatch.setattr("warehouse_dashboard.client.requests.request", fake)
        monkeypatch.setenv("WAREHOUSE_DASHBOARD_MODE", "public")
        monkeypatch.setenv("WAREHOUSE_API_URL", "http://catalog")
        monkeypatch.setenv("WAREHOUSE_GUEST_API_URL", "http://guest")

        at = AppTest.from_file(str(root / "src/warehouse_dashboard/app.py"), default_timeout=25).run()
        at.sidebar.radio[0].set_value("Guest experiments").run()
        assert not at.exception
        assert not any(b.label == "Run six strategies" for b in at.button)

        next(t for t in at.text_input if t.label == "Invite code").set_value(invite_code)
        next(b for b in at.button if b.label == "Guest sign in").click().run()
        assert not at.exception, at.exception
        assert any("Portfolio Reviewer" in s.value for s in at.success)

        next(s for s in at.slider if s.label == "SKUs").set_value(8)
        next(s for s in at.slider if s.label == "Weeks").set_value(3)
        next(n for n in at.number_input if n.label == "Random seed").set_value(77)
        next(b for b in at.button if b.label == "Run six strategies").click().run()
        assert not at.exception, at.exception

        for _ in range(10):
            if any(m.label == "Lowest modeled objective" for m in at.metric):
                break
            at.run()
        assert submitted_params == [(8, 3, 77, 100)]
        assert any(m.label == "Lowest modeled objective" for m in at.metric)

        next(b for b in at.button if b.label == "Guest sign out").click().run()
        assert not at.exception, at.exception
        assert any(t.label == "Invite code" for t in at.text_input)
