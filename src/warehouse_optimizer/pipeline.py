"""Runnable batch pipeline. JSON diagnostics, CSV inputs/outputs, no cloud dependencies."""
import argparse,json,logging,platform
from pathlib import Path
from importlib.metadata import version
import pandas as pd
from .data import generate
from .validation import validate_inputs,validate_solution
from .baselines import allocate
from .optimization import optimize
from .metrics import evaluate,utilization

def run(config,output):
    mode=config.get("mode","independent")
    if mode=="strategy_study":
        from .strategy_study import run_study
        allowed={"mode","n_skus","weeks","seed","capacities","time_limit","mip_gap","relax_future"}
        if set(config)-allowed:raise ValueError(f"Unknown config: {set(config)-allowed}")
        output=Path(output)
        run_study(output,
                  n_skus=config.get("n_skus",30),
                  weeks=config.get("weeks",12),
                  seed=config.get("seed",42),
                  capacities=tuple(config.get("capacities",(80,100,120))),
                  time_limit=config.get("time_limit",2.),
                  mip_gap=config.get("mip_gap",.05),
                  workers=1,
                  relax_future=bool(config.get("relax_future",False)))
        return pd.read_csv(output/"comparison.csv"),pd.read_csv(output/"solver_diagnostics.csv")
    if mode=="dynamic":
        from .dynamic_pipeline import run_dynamic
        return run_dynamic(config,output)
    if mode=="network":
        from .network_pipeline import run_network
        return run_network(config,output)
    if mode!="independent":raise ValueError("Unknown optimization mode")
    config={k:v for k,v in config.items() if k!="mode"}
    output=Path(output); output.mkdir(parents=True,exist_ok=True)
    allowed={"n_skus","n_dcs","seed","weeks","time_limit","mip_gap"}
    if set(config)-allowed: raise ValueError(f"Unknown config: {set(config)-allowed}")
    sc=generate(**{k:v for k,v in config.items() if k in {"n_skus","n_dcs","seed","weeks"}})
    validate_inputs(sc.skus,sc.capacities)
    plans={k:allocate(sc.skus,sc.capacities,k) for k in ["manual","abc","greedy"]}
    result=optimize(sc.skus,sc.capacities,time_limit=config.get("time_limit",8),mip_gap=config.get("mip_gap",.01),baseline=plans["greedy"])
    plans["optimized"]=result.plan
    metrics=[]; utils=[]
    for method,p in plans.items():
        validate_solution(sc.skus,sc.capacities,p)
        p.to_csv(output/f"allocation_{method}.csv",index=False)
        metrics.append({"method":method,**evaluate(sc.skus,sc.capacities,p)})
        u=utilization(sc.skus,sc.capacities,p);u.insert(0,"method",method);utils.append(u)
    table=pd.DataFrame(metrics)
    table.to_csv(output/"comparison.csv",index=False)
    pd.concat(utils,ignore_index=True).to_csv(output/"utilization.csv",index=False)
    result.diagnostics.to_csv(output/"solver_diagnostics.csv",index=False)
    sc.skus.to_csv(output/"sku_planning.csv",index=False)
    sc.history.to_csv(output/"historical_demand.csv",index=False)
    sc.capacities.to_csv(output/"capacity.csv",index=False)
    payload={"config":config,"versions":{"python":platform.python_version(),"pyomo":version("pyomo"),"highspy":version("highspy")},
             "rows":len(sc.skus),"metrics":metrics,
             "solver_diagnostics":json.loads(result.diagnostics.to_json(orient="records"))}
    (output/"run_manifest.json").write_text(json.dumps(payload,indent=2,allow_nan=False)+"\n")
    return table,result.diagnostics

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",default="configs/demo.json")
    parser.add_argument("--output",default="results/latest")
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    logging.info("Starting warehouse run")
    metrics,diag=run(json.loads(Path(args.config).read_text()),args.output)
    print(metrics[["method","objective","picking_cost","fill_rate","unmet"]].to_string(index=False))
    print(diag.to_string(index=False))
    logging.info("Run complete: %s",args.output)

if __name__=="__main__": main()
