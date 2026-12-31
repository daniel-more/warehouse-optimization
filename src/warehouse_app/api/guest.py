"""Isolated invited-guest demo. No private API, volume, or arbitrary configuration."""
import hmac, json, os, secrets, subprocess, sys, tempfile, threading, time
from collections import deque
from pathlib import Path
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

class Login(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    password: str=Field(min_length=1,max_length=256)

class Run(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    capacity_pct: Literal[80,100,120]

def run_guest(capacity):
    """Hard wall-clock limit on a subprocess, fixed dataset/seed/solver budget."""
    with tempfile.TemporaryDirectory(prefix="warehouse-demo-") as d:
        env={k:v for k,v in os.environ.items() if k not in ("WAREHOUSE_GUEST_PASSWORD","WAREHOUSE_API_KEY","WAREHOUSE_DASHBOARD_PASSWORD")}
        subprocess.run([sys.executable,"-m","warehouse_optimizer.strategy_study","--small",
                        "--capacity",str(capacity),"--time-limit","1","--output",d],
                       env=env,check=True,timeout=150,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        import pandas as pd
        root=Path(d)
        payload={k:json.loads(pd.read_csv(root/f"{k}.csv").to_json(orient="records"))
                 for k in ("comparison","weekly","inventory","flows","utilization","shortages","solver_diagnostics")
                 if (root/f"{k}.csv").is_file()}
        manifest=json.loads((root/"run_manifest.json").read_text())
        payload["config"]=manifest.get("config",{})
        return payload

class GuestService:
    def __init__(self,password,runner=run_guest,clock=time.monotonic):
        self.password=password;self.runner=runner;self.clock=clock
        self.lock=threading.Lock();self.sessions={};self.failures=deque();self.runs=deque();self.active=None
    @property
    def enabled(self):return 16<=len(self.password)<=256
    def _purge(self,now):
        for token,s in list(self.sessions.items()):
            if now>=s["expires"] and token!=self.active:self.sessions.pop(token,None)
        while self.failures and now-self.failures[0]>=60:self.failures.popleft()
        while self.runs and now-self.runs[0]>=3600:self.runs.popleft()
    def login(self,password):
        if not self.enabled:raise HTTPException(503,"Guest access disabled")
        with self.lock:
            now=self.clock();self._purge(now)
            if len(self.failures)>=5:raise HTTPException(429,"Too many login attempts. Wait a minute.")
            if not hmac.compare_digest(password.encode(),self.password.encode()):
                self.failures.append(now);raise HTTPException(401,"Invalid guest password")
            if len(self.sessions)>=32:raise HTTPException(429,"Guest session limit reached")
            token=secrets.token_urlsafe(32)
            self.sessions[token]={"expires":now+7200,"last_run":None,"job":None}
            return {"token":token,"expires_in":7200}
    def _session(self,authorization):
        if not self.enabled:raise HTTPException(503,"Guest access disabled")
        token=authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
        now=self.clock();self._purge(now)
        s=self.sessions.get(token)
        if not s or now>=s["expires"]:raise HTTPException(401,"Guest session expired or missing")
        return token,s
    def status(self,authorization):
        with self.lock:
            _,s=self._session(authorization)
            return {"job":s["job"]}
    def logout(self,authorization):
        with self.lock:
            token,_=self._session(authorization)
            self.sessions.pop(token,None)
        return {"ok":True}
    def submit(self,authorization,capacity):
        with self.lock:
            token,s=self._session(authorization)
            now=self.clock()
            if self.active is not None:raise HTTPException(429,"Another guest experiment is running. Try again shortly.")
            if len(self.runs)>=10 or (s["last_run"] is not None and now-s["last_run"]<30):
                raise HTTPException(429,"Guest execution limit reached. Try again later.")
            self.active=token;self.runs.append(now);s["last_run"]=now
            s["job"]={"status":"running","capacity_pct":capacity}
        threading.Thread(target=self._execute,args=(token,capacity),daemon=True).start()
        return {"status":"running","capacity_pct":capacity}
    def _execute(self,token,capacity):
        try:result=self.runner(capacity);job={"status":"completed","capacity_pct":capacity,"result":result}
        except Exception:job={"status":"failed","capacity_pct":capacity,"error":"Experiment did not complete within the demo limits. Try the reference results."}
        finally:
            with self.lock:
                if token in self.sessions:self.sessions[token]["job"]=job
                self.active=None

def create_guest_app(password=None,runner=run_guest,clock=time.monotonic):
    service=GuestService(os.getenv("WAREHOUSE_GUEST_PASSWORD","") if password is None else password,runner,clock)
    app=FastAPI(title="Invited guest experiment",docs_url=None,redoc_url=None,openapi_url=None)
    @app.get("/health")
    def health():return {"status":"ok","enabled":service.enabled}
    @app.post("/login")
    def login(payload:Login):return service.login(payload.password)
    @app.post("/run",status_code=202)
    def run(payload:Run,authorization:str|None=Header(None)):return service.submit(authorization,payload.capacity_pct)
    @app.get("/status")
    def status(authorization:str|None=Header(None)):return service.status(authorization)
    @app.post("/logout")
    def logout(authorization:str|None=Header(None)):return service.logout(authorization)
    return app
app=create_guest_app()
