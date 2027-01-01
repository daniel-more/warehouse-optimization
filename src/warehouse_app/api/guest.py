"""Isolated invited-guest demo. No private API, job volume, or arbitrary configuration."""
import hmac
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..guest_invites import InviteStore


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str | None = Field(default=None, min_length=1, max_length=256)
    password: str | None = Field(default=None, min_length=1, max_length=256)

    @model_validator(mode="after")
    def check_secret(self):
        if bool(self.code) == bool(self.password):
            raise ValueError("Provide either code or password")
        return self

    @property
    def secret(self) -> str:
        return self.code if self.code is not None else self.password


class Run(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    n_skus: int = Field(default=6, ge=2, le=10)
    weeks: int = Field(default=4, ge=2, le=4)
    seed: int = Field(default=42, ge=0, le=2**32 - 1001)
    capacity_pct: Literal[100] = 100


def run_guest(n_skus=6, weeks=4, seed=42, capacity_pct=100):
    """Hard wall-clock limit on a single-worker subprocess with strictly bounded inputs."""
    with tempfile.TemporaryDirectory(prefix="warehouse-demo-") as d:
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in (
                "WAREHOUSE_GUEST_PASSWORD",
                "WAREHOUSE_GUEST_DB",
                "WAREHOUSE_API_KEY",
                "WAREHOUSE_DASHBOARD_PASSWORD",
            )
        }
        subprocess.run(
            [
                sys.executable,
                "-m",
                "warehouse_optimizer.strategy_study",
                "--skus",
                str(n_skus),
                "--weeks",
                str(weeks),
                "--seed",
                str(seed),
                "--capacity",
                str(capacity_pct),
                "--time-limit",
                "2",
                "--mip-gap",
                "0.05",
                "--workers",
                "1",
                "--relax-future",
                "--output",
                d,
            ],
            env=env,
            check=True,
            timeout=150,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        import pandas as pd

        root = Path(d)
        payload = {
            k: json.loads(pd.read_csv(root / f"{k}.csv").to_json(orient="records"))
            for k in (
                "comparison",
                "weekly",
                "inventory",
                "flows",
                "utilization",
                "shortages",
                "solver_diagnostics",
            )
            if (root / f"{k}.csv").is_file()
        }
        manifest = json.loads((root / "run_manifest.json").read_text())
        payload["config"] = manifest.get("config", {})
        return payload


def _account_info(session, invite_rec=None):
    if invite_rec is not None:
        return {
            "label": invite_rec["label"],
            "auth_type": "invite",
            "max_runs": invite_rec["max_runs"],
            "runs_used": invite_rec["runs_used"],
            "runs_remaining": invite_rec["runs_remaining"],
            "expires_at": invite_rec["expires_at"],
        }
    return {
        "label": session.get("label", "Guest demo"),
        "auth_type": "shared",
        "max_runs": None,
        "runs_used": None,
        "runs_remaining": None,
        "expires_at": None,
    }


class GuestService:
    def __init__(
        self,
        password="",
        runner=run_guest,
        clock=time.monotonic,
        invites: InviteStore | None = None,
    ):
        self.password = password or ""
        self.runner = runner
        self.clock = clock
        self.invites = invites
        self.lock = threading.Lock()
        self.sessions = {}
        self.failures = deque()
        self.runs = deque()
        self.active = None

    @property
    def password_enabled(self) -> bool:
        return 16 <= len(self.password) <= 256

    @property
    def invites_enabled(self) -> bool:
        return self.invites is not None and self.invites.has_valid_invites()

    @property
    def enabled(self) -> bool:
        return self.password_enabled or self.invites_enabled

    def _purge(self, now):
        for token, s in list(self.sessions.items()):
            if now >= s["expires"] and token != self.active:
                self.sessions.pop(token, None)
        while self.failures and now - self.failures[0] >= 60:
            self.failures.popleft()
        while self.runs and now - self.runs[0] >= 3600:
            self.runs.popleft()

    def login(self, secret: str):
        if not self.enabled:
            raise HTTPException(503, "Guest access disabled")
        with self.lock:
            now = self.clock()
            self._purge(now)
            if len(self.failures) >= 5:
                raise HTTPException(429, "Too many login attempts. Wait a minute.")

            invite_rec = None
            invite_status = "invalid"
            if self.invites is not None:
                invite_status, invite_rec = self.invites.verify(secret)

            shared_ok = (
                invite_status == "invalid"
                and self.password_enabled
                and hmac.compare_digest(secret.encode(), self.password.encode())
            )

            if invite_status != "ok" and not shared_ok:
                self.failures.append(now)
                if invite_status == "revoked":
                    raise HTTPException(401, "Invite code has been revoked")
                if invite_status == "expired":
                    raise HTTPException(401, "Invite code has expired")
                if invite_status == "exhausted":
                    raise HTTPException(401, "Invite code run quota reached")
                raise HTTPException(401, "Invalid invite code")

            if len(self.sessions) >= 32:
                raise HTTPException(429, "Guest session limit reached")

            token = secrets.token_urlsafe(32)
            session = {
                "expires": now + 7200,
                "last_run": None,
                "job": None,
                "invite_id": invite_rec["id"] if invite_rec else None,
                "label": invite_rec["label"] if invite_rec else "Guest demo",
            }
            self.sessions[token] = session
            account = _account_info(session, invite_rec)
            return {"token": token, "expires_in": 7200, **account}

    def _session(self, authorization):
        if not self.enabled:
            raise HTTPException(503, "Guest access disabled")
        token = (
            authorization[7:]
            if authorization and authorization.startswith("Bearer ")
            else ""
        )
        now = self.clock()
        self._purge(now)
        s = self.sessions.get(token)
        if not s or now >= s["expires"]:
            raise HTTPException(401, "Guest session expired or missing")
        invite_rec = None
        if s["invite_id"] is not None:
            if self.invites is None:
                self.sessions.pop(token, None)
                raise HTTPException(401, "Invite code unavailable")
            valid, invite_rec = self.invites.get_state(s["invite_id"])
            if not valid:
                self.sessions.pop(token, None)
                raise HTTPException(401, "Invite code revoked or expired")
        return token, s, invite_rec

    def status(self, authorization):
        with self.lock:
            _, s, invite_rec = self._session(authorization)
            return {"job": s["job"], "account": _account_info(s, invite_rec)}

    def logout(self, authorization):
        with self.lock:
            token, _, _ = self._session(authorization)
            self.sessions.pop(token, None)
        return {"ok": True}

    def submit(self, authorization, run: Run):
        with self.lock:
            token, s, invite_rec = self._session(authorization)
            now = self.clock()
            if self.active is not None:
                raise HTTPException(
                    429, "Another guest experiment is running. Try again shortly."
                )
            if len(self.runs) >= 10 or (
                s["last_run"] is not None and now - s["last_run"] < 30
            ):
                raise HTTPException(
                    429, "Guest execution limit reached. Try again later."
                )
            if s["invite_id"] is not None:
                code_status, updated_rec = self.invites.consume_run(s["invite_id"])
                if code_status == "exhausted":
                    raise HTTPException(429, "Invite run quota reached.")
                if code_status != "ok":
                    self.sessions.pop(token, None)
                    raise HTTPException(401, "Invite code revoked or expired")
                invite_rec = updated_rec
            params = {
                "n_skus": run.n_skus,
                "weeks": run.weeks,
                "seed": run.seed,
                "capacity_pct": run.capacity_pct,
            }
            self.active = token
            self.runs.append(now)
            s["last_run"] = now
            s["job"] = {"status": "running", **params}
            account = _account_info(s, invite_rec)
        threading.Thread(
            target=self._execute, args=(token, params), daemon=True
        ).start()
        return {"status": "running", **params, "account": account}

    def _execute(self, token, params):
        try:
            result = self.runner(**params)
            job = {"status": "completed", **params, "result": result}
        except Exception:
            job = {
                "status": "failed",
                **params,
                "error": "Experiment did not complete within the demo limits. Try the reference results.",
            }
        finally:
            with self.lock:
                if token in self.sessions:
                    self.sessions[token]["job"] = job
                self.active = None


def create_guest_app(
    password=None,
    runner=run_guest,
    clock=time.monotonic,
    invite_db=None,
    now_fn=None,
):
    resolved_password = (
        os.getenv("WAREHOUSE_GUEST_PASSWORD", "") if password is None else password
    )
    resolved_db = (
        os.getenv("WAREHOUSE_GUEST_DB", "").strip()
        if invite_db is None
        else str(invite_db).strip()
    )
    invites = None
    if resolved_db:
        invites = InviteStore(resolved_db, now_fn=now_fn) if now_fn else InviteStore(resolved_db)
        invites.initialize()

    service = GuestService(resolved_password, runner, clock, invites=invites)
    app = FastAPI(
        title="Invited guest experiment",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "enabled": service.enabled,
            "invite_codes_enabled": service.invites_enabled,
            "shared_password_enabled": service.password_enabled,
        }

    @app.post("/login")
    def login(payload: Login):
        return service.login(payload.secret)

    @app.post("/run", status_code=202)
    def run(payload: Run, authorization: str | None = Header(None)):
        return service.submit(authorization, payload)

    @app.get("/status")
    def status(authorization: str | None = Header(None)):
        return service.status(authorization)

    @app.post("/logout")
    def logout(authorization: str | None = Header(None)):
        return service.logout(authorization)

    return app


app = create_guest_app()
