"""Independent state transition and accounting; no implicit relocation or negative inventory."""
from dataclasses import dataclass
import math
from .dynamic_data import State

TOL=1e-5
@dataclass(frozen=True)
class Plan:
    placed: dict
    picked: dict
    unmet: dict

def transition(z,state,arrivals,demand,plan,exclusive=True,zone_holding=.06,upstream_holding=.02):
    I=z["I"]; R=z["R"]; arcs={k for k,v in z["eligible"].items() if v}
    dk={(i,r) for i in I for r in R}
    def check(d,keys,dense=False):
        if (set(d)!=keys if dense else not set(d)<=keys) or any(not math.isfinite(v) or v < -TOL for v in d.values()):
            raise ValueError("Invalid quantity or keys")
    check(state.upstream,set(I),True);check(state.zone,arcs)
    check(arrivals,set(I),True);check(demand,dk,True)
    check(plan.placed,arcs);check(plan.picked,{(*k,r) for k in arcs for r in R});check(plan.unmet,dk,True)
    if not all(math.isfinite(v) and v>=0 for v in [zone_holding,upstream_holding]):raise ValueError("Invalid holding costs")
    pre={k:state.zone.get(k,0)+plan.placed.get(k,0) for k in arcs}
    upstream={i:state.upstream[i]+arrivals[i] for i in I}
    for k,p in plan.placed.items():
        b=z["carton"][k[0]]
        if abs(p/b-round(p/b))>TOL:raise ValueError("Placement must be whole cartons")
        upstream[k[0]]-=p
    if min(upstream.values()) < -TOL:raise ValueError("Shared upstream stock exceeded")
    volume={k:0. for k in z["space"]}; minutes={k:0. for k in z["minutes"]}; areas={}
    for k,v in pre.items():
        i,j,a=k; volume[j,a]+=v*z["vol"][i]
        if v>TOL:areas[i,j]=areas.get((i,j),0)+1
    if any(v>z["space"][k]+TOL for k,v in volume.items()):raise ValueError("Pre-pick storage capacity exceeded")
    if exclusive and any(v>1 for v in areas.values()):raise ValueError("Area exclusivity violated")
    ending=pre.copy(); served={k:0. for k in dk}; pickcost=outcost=0.
    for (i,j,a,r),q in plan.picked.items():
        k=i,j,a; ending[k]-=q;served[i,r]+=q;minutes[j,a]+=q*z["time"][k]
        pickcost+=q*z["pick"][k];outcost+=q*z["outbound"][j,r]
    if min(ending.values(),default=0.) < -TOL:raise ValueError("Picked beyond stock")
    if any(v>z["minutes"][k]+TOL for k,v in minutes.items()):raise ValueError("Throughput exceeded")
    if any(abs(served[k]+plan.unmet[k]-demand[k])>TOL for k in dk):raise ValueError("Demand not balanced")
    for i in I:
        before=state.upstream[i]+arrivals[i]+sum(v for k,v in state.zone.items() if k[0]==i)
        after=upstream[i]+sum(v for k,v in ending.items() if k[0]==i)+sum(served[i,r] for r in R)
        if abs(before-after)>TOL:raise ValueError("Inventory not conserved")
    next_state=State({k:max(0.,v) for k,v in upstream.items()},{k:max(0.,v) for k,v in ending.items() if v>TOL})
    inbound=sum(v*z["inbound"][k[:2]] for k,v in plan.placed.items())
    holding=zone_holding*sum(next_state.zone.values())+upstream_holding*sum(next_state.upstream.values())
    penalty=sum(v*z["penalty"][k[0]] for k,v in plan.unmet.items())
    metrics=dict(inbound_cost=inbound,picking_cost=pickcost,outbound_cost=outcost,holding_cost=holding,
                 shortage_cost=penalty,direct_cost=inbound+pickcost+outcost+holding,
                 objective=inbound+pickcost+outcost+holding+penalty,demand=sum(demand.values()),
                 fulfilled=sum(served.values()),unmet=sum(plan.unmet.values()),placed=sum(plan.placed.values()),
                 upstream_end=sum(next_state.upstream.values()),zone_end=sum(next_state.zone.values()))
    return next_state,metrics,volume,minutes
