"""Submit one real small job to the running API and validate results."""
import json
import os
import time
import urllib.request

BASE=os.getenv("WAREHOUSE_API_URL","http://127.0.0.1:8000").rstrip("/")
KEY=os.getenv("WAREHOUSE_API_KEY","")
def request(path,payload=None):
    headers={"X-API-Key":KEY} if KEY else {}
    if payload is not None:headers["Content-Type"]="application/json"
    req=urllib.request.Request(BASE+path,data=json.dumps(payload).encode() if payload is not None else None,headers=headers)
    with urllib.request.urlopen(req,timeout=10) as response:return response.read()
def read(path,payload=None):return json.loads(request(path,payload))
def main():
    assert read("/health")["status"]=="ok"
    preset=read("/api/v1/scenarios/dynamic_small")
    job=read("/api/v1/jobs",{"name":"API smoke test","config":preset["config"]})
    url="/api/v1/jobs/"+job["id"]
    print("Submitted",job["id"],flush=True)
    end=time.monotonic()+120
    while time.monotonic()<end:
        job=read(url);print(job["status"],flush=True)
        if job["status"] in ("completed","failed","cancelled"):break
        time.sleep(1)
    if job["status"]!="completed":raise SystemExit(f"Job did not complete: {job}")
    rows=read(url+"/results");assert len(rows)==3
    assert read(url+"/diagnostics")
    assert b"objective" in request(url+"/files/comparison.csv")
    print(json.dumps(rows,indent=2))
    print("API smoke test passed")
if __name__=="__main__":main()
