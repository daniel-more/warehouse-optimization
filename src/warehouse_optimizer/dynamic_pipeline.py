"""Batch interface for reproducible dynamic-policy experiments."""
import json,platform
from pathlib import Path
from importlib.metadata import version
import pandas as pd
from .dynamic_data import generate_dynamic
from .rolling_horizon import compare

def run_dynamic(config,output):
    allowed={"mode","n_skus","n_dcs","n_regions","seed","weeks","horizons","exclusive","zone_holding","upstream_holding","time_limit","mip_gap","relax_future"}
    if set(config)-allowed:raise ValueError(f"Unknown config: {set(config)-allowed}")
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    s=generate_dynamic(**{k:v for k,v in config.items() if k in {"n_skus","n_dcs","n_regions","seed","weeks"}})
    opts={k:v for k,v in config.items() if k in {"horizons","exclusive","zone_holding","upstream_holding","time_limit","mip_gap","relax_future"}}
    tables=compare(s,**opts)
    for k,v in s.network.tables().items():v.to_csv(output/f"input_{k}.csv",index=False)
    pd.DataFrame([(t,i,v) for t,d in s.arrivals.items() for i,v in d.items()],columns=["week","sku","units"]).to_csv(output/"input_arrivals.csv",index=False)
    pd.DataFrame([(t,i,r,v) for t,d in s.actual.items() for (i,r),v in d.items()],columns=["week","sku","region","actual"]).to_csv(output/"input_actual.csv",index=False)
    pd.DataFrame([(o,t,i,r,v) for (o,t),d in s.forecasts.items() for (i,r),v in d.items()],columns=["origin","target","sku","region","forecast"]).to_csv(output/"input_forecast_vintages.csv",index=False)
    pd.DataFrame([(i,"UPSTREAM","upstream",v) for i,v in s.initial.upstream.items()]+[(*k,v) for k,v in s.initial.zone.items()],columns=["sku","dc","area","units"]).to_csv(output/"input_initial_inventory.csv",index=False)
    for k,v in tables.items():v.to_csv(output/f"{k}.csv",index=False)
    manifest={"config":config,"versions":{"python":platform.python_version(),"pyomo":version("pyomo"),"highspy":version("highspy")},
              "comparison":json.loads(tables["comparison"].to_json(orient="records")),
              "solver_counts":json.loads(tables["solver_diagnostics"].groupby(["method","stage","source"]).size().rename("count").reset_index().to_json(orient="records"))}
    (output/"run_manifest.json").write_text(json.dumps(manifest,indent=2,allow_nan=False)+"\n")
    return tables["comparison"],tables["solver_diagnostics"]
