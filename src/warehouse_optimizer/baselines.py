"""Deterministic policies subject to the SAME constraints as MILP."""
import math
import pandas as pd
from .data import AREAS
from .validation import validate_solution

def allocate(skus,caps,method="greedy"):
    if method not in {"abc","greedy","manual"}: raise ValueError("Unknown baseline")
    from .validation import validate_inputs
    validate_inputs(skus,caps)
    results=[]
    for dc,items in skus.groupby("dc",sort=True):
        available=caps[caps.dc==dc].set_index("area")
        space=available.volume_capacity.to_dict(); minutes=available.minute_capacity.to_dict()
        items=items.copy()
        items["priority"]=items.demand*(items.unmet_penalty-items[["manual_cost","auto_cost"]].min(axis=1))/(items.volume*items.demand.clip(lower=1))
        if method=="greedy":
            items=items.sort_values(["priority","demand","sku"],ascending=[False,False,True])
        else:
            items=items.sort_values(["abc","demand","sku"],ascending=[True,False,True])
        for r in items.itertuples():
            options=[]
            for a in AREAS:
                if (a=="auto" and (not r.auto_eligible or method=="manual")): continue
                t=getattr(r,a+"_minutes"); cost=getattr(r,a+"_cost")
                max_k=max(0,math.floor(min(r.stock,space[a]/r.volume)/r.carton+1e-10))
                q=max(0,min(r.demand,max_k*r.carton,minutes[a]/t))
                # Only allocate beneficial fulfillment, accounting for shortage penalty.
                if q<=1e-9 or cost>=r.unmet_penalty: continue
                k=min(max_k,math.ceil(q/r.carton-1e-10))
                options.append((a,k,q,(r.unmet_penalty-cost)*q))
            if options:
                if method=="abc":
                    # Velocity rule: A goes to auto when viable; B/C prefer manual.
                    first="auto" if r.abc=="A" else "manual"
                    # Prefer full fulfillment; otherwise choose greater served quantity.
                    a,k,q,_=max(options,key=lambda z:(z[2],z[0]==first,z[3]))
                else:
                    a,k,q,_=max(options,key=lambda z:(z[3],z[2],z[0]))
                p=k*r.carton;space[a]-=p*r.volume;minutes[a]-=q*getattr(r,a+"_minutes")
            else:
                a,k,q,p="none",0,0.,0.
            results.append(dict(dc=dc,sku=r.sku,area=a,cartons=k,placed=p,picked=q,unmet=r.demand-q))
    plan=pd.DataFrame(results).sort_values(["dc","sku"]).reset_index(drop=True)
    validate_solution(skus,caps,plan)
    return plan
