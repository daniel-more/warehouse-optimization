"""MILP placement over a forecast window; LP recourse for actual dispatch."""
import math,time
import pyomo.environ as pyo
from .inventory_state import Plan,transition,TOL
from .optimization import _finite

def greedy_week(z,state,arrivals,demand,exclusive=True,fixed=None):
    """Cost-ranked myopic heuristic; fixed placement means dispatch only."""
    I,R=z["I"],z["R"]; arcs=[k for k,v in z["eligible"].items() if v]
    placed={} if fixed is None else dict(fixed)
    qty={k:state.zone.get(k,0)+placed.get(k,0) for k in arcs}
    stock={i:state.upstream[i]+arrivals[i]-sum(v for k,v in placed.items() if k[0]==i) for i in I}
    space={k:v for k,v in z["space"].items()}; minutes=z["minutes"].copy()
    used={}
    for k,v in qty.items():
        i,j,a=k;space[j,a]-=v*z["vol"][i]
        if v>TOL:used[i,j]=a
    picked={}; unmet={}
    for i,r in sorted(demand,key=lambda k:(-z["penalty"][k[0]],-demand[k],k)):
        need=demand[i,r]; b=z["carton"][i]
        while need>TOL:
            choices=[]
            for k in arcs:
                ii,j,a=k
                if i!=ii:continue
                cap=max(0.,minutes[j,a]/z["time"][k])
                cost=z["pick"][k]+z["outbound"][j,r]
                q=min(need,qty[k],cap)
                if q>TOL and cost<z["penalty"][i]:choices.append((cost,k,q,0.))
                if fixed is None and (not exclusive or used.get((i,j),a)==a):
                    n=max(0,min(math.floor((stock[i]+TOL)/b),math.floor((space[j,a]+TOL)/(b*z["vol"][i])),math.ceil(max(0.,min(need,cap)-qty[k])/b)))
                    q=min(need,qty[k]+n*b,cap)
                    if n and q>TOL:
                        marginal=(q*cost+n*b*z["inbound"][i,j])/q
                        if marginal<z["penalty"][i]:choices.append((marginal,k,q,n*b))
            if not choices:break
            _,k,q,p=min(choices,key=lambda x:(x[0],-x[2],x[1]))
            _,j,a=k
            if p:
                placed[k]=placed.get(k,0)+p;qty[k]+=p;stock[i]-=p;space[j,a]-=p*z["vol"][i];used[i,j]=a
            qty[k]-=q;minutes[j,a]-=q*z["time"][k];need-=q
            picked[(*k,r)]=picked.get((*k,r),0)+q
        unmet[i,r]=max(0.,need)
    return Plan(placed,picked,unmet)

def build_model(z,state,arrivals,forecasts,exclusive=True,zone_holding=.06,upstream_holding=.02,fixed=None,placement_caps=None):
    """Forecasts/arrivals indexed 0..H-1, fixed allowed for one-week LP."""
    H=len(forecasts); A=[k for k,v in z["eligible"].items() if v]; I=z["I"];R=z["R"]
    by_i={i:[k for k in A if k[0]==i] for i in I}
    by_area={k:[a for a in A if a[1:]==k] for k in z["space"]}
    by_dc={(i,j):[k for k in by_i[i] if k[1]==j] for i in I for j in z["J"]}
    m=pyo.ConcreteModel();m.T=pyo.RangeSet(0,H-1);m.A=pyo.Set(dimen=3,initialize=A);m.I=pyo.Set(initialize=I);m.R=pyo.Set(initialize=R)
    m.K=pyo.Var(m.T,m.A,domain=pyo.NonNegativeIntegers if fixed is None else pyo.NonNegativeReals)
    m.Q=pyo.Var(m.T,m.A,m.R,domain=pyo.NonNegativeReals)
    m.E=pyo.Var(m.T,m.A,domain=pyo.NonNegativeReals);m.B=pyo.Var(m.T,m.I,domain=pyo.NonNegativeReals)
    m.U=pyo.Var(m.T,m.I,m.R,domain=pyo.NonNegativeReals)
    def pre(t,k):return (state.zone.get(k,0.) if t==0 else m.E[t-1,k])+z["carton"][k[0]]*m.K[t,k]
    m.balance=pyo.Constraint(m.T,m.A,rule=lambda m,t,i,j,a:m.E[t,i,j,a]==pre(t,(i,j,a))-sum(m.Q[t,i,j,a,r] for r in R))
    m.upstream=pyo.Constraint(m.T,m.I,rule=lambda m,t,i:m.B[t,i]==(state.upstream[i] if t==0 else m.B[t-1,i])+arrivals[t][i]-sum(z["carton"][i]*m.K[t,k] for k in by_i[i]))
    m.demand=pyo.Constraint(m.T,m.I,m.R,rule=lambda m,t,i,r:sum(m.Q[t,k,r] for k in by_i[i])+m.U[t,i,r]==forecasts[t][i,r])
    m.storage=pyo.ConstraintList();m.throughput=pyo.ConstraintList()
    for t in m.T:
        for k,aa in by_area.items():
            if aa:
                m.storage.add(sum(z["vol"][a[0]]*pre(t,a) for a in aa)<=z["space"][k])
                m.throughput.add(sum(z["time"][a]*m.Q[t,a,r] for a in aa for r in R)<=z["minutes"][k])
    if placement_caps is not None:
        m.dc_quota=pyo.ConstraintList()
        for t in m.T:
            for (i,j),aa in by_dc.items():
                if aa:
                    m.dc_quota.add(sum(z["carton"][i]*m.K[t,k] for k in aa)<=placement_caps[t][i,j])
    if exclusive and fixed is None:
        m.Y=pyo.Var(m.T,m.A,domain=pyo.Binary);m.link=pyo.ConstraintList();m.one=pyo.ConstraintList()
        for t in m.T:
            for k in A:m.link.add(pre(t,k)<=z["space"][k[1:]]/z["vol"][k[0]]*m.Y[t,k])
            for aa in by_dc.values():
                if aa:m.one.add(sum(m.Y[t,k] for k in aa)<=1)
    if fixed is not None:
        if H!=1:raise ValueError("Fixed placement only for one-week dispatch")
        for k in A:m.K[0,k].fix(fixed.get(k,0.)/z["carton"][k[0]])
    m.obj=pyo.Objective(expr=sum(sum(z["inbound"][k[:2]]*z["carton"][k[0]]*m.K[t,k]+zone_holding*m.E[t,k]+sum((z["pick"][k]+z["outbound"][k[1],r])*m.Q[t,k,r] for r in R) for k in A)+sum(upstream_holding*m.B[t,i]+sum(z["penalty"][i]*m.U[t,i,r] for r in R) for i in I) for t in m.T))
    return m

def solve_window(z,state,arrivals,forecasts,exclusive=True,zone_holding=.06,upstream_holding=.02,time_limit=2.,mip_gap=.03,fixed=None,heuristic_only=False,placement_caps=None,fallback_plans=None):
    kwargs=dict(exclusive=exclusive,zone_holding=zone_holding,upstream_holding=upstream_holding)
    def evaluate(plans):
        s=state;total=0.
        for t,p in enumerate(plans):
            s,met,_,_=transition(z,s,arrivals[t],forecasts[t],p,**kwargs);total+=met["objective"]
        return total
    s=state;fallback=[]
    for t,d in enumerate(forecasts):
        p=(fallback_plans[t] if fallback_plans is not None else
           greedy_week(z,s,arrivals[t],d,exclusive,fixed if t==0 else None))
        s,_,_,_=transition(z,s,arrivals[t],d,p,**kwargs);fallback.append(p)
    def check_caps(plans):
        if placement_caps is None:return
        for t,p in enumerate(plans):
            for (i,j),q in placement_caps[t].items():
                if sum(v for k,v in p.placed.items() if k[:2]==(i,j))>q+TOL:
                    raise ValueError("Rule-based DC quota exceeded")
    check_caps(fallback)
    base=evaluate(fallback);diag=dict(source="greedy",termination="heuristic",objective=base,bound=None,gap=None,seconds=0.,heuristic_objective=base)
    if heuristic_only:return fallback,diag
    start=time.perf_counter()
    try:
        m=build_model(z,state,arrivals,forecasts,exclusive,zone_holding,upstream_holding,fixed,placement_caps)
        solver=pyo.SolverFactory("appsi_highs");solver.options.update(time_limit=time_limit,mip_rel_gap=mip_gap,threads=1)
        result=solver.solve(m,load_solutions=False)
        diag["termination"]=str(result.solver.termination_condition)
        diag["bound"]=_finite(result.problem.lower_bound)
        if len(result.solution):
            m.solutions.load_from(result)
            plans=[]
            for t in m.T:
                placed={k:round(pyo.value(m.K[t,k]))*z["carton"][k[0]] for k in m.A if pyo.value(m.K[t,k])>.5}
                if fixed is not None:placed=dict(fixed)
                picked={(*k,r):max(0.,pyo.value(m.Q[t,k,r])) for k in m.A for r in m.R if pyo.value(m.Q[t,k,r])>1e-8}
                unmet={(i,r):max(0.,pyo.value(m.U[t,i,r])) for i in m.I for r in m.R}
                plans.append(Plan(placed,picked,unmet))
            check_caps(plans)
            val=evaluate(plans)
            if abs(val-pyo.value(m.obj))>max(1e-4,abs(val)*1e-7):raise ValueError("Model objective/accounting mismatch")
            if val<=base+TOL:
                fallback=plans;diag.update(source="solver",objective=val)
        if diag["bound"] is not None:diag["gap"]=max(0.,diag["objective"]-diag["bound"])/max(1.,abs(diag["objective"]))
    except Exception as exc:
        diag["termination"]=f"fallback: {type(exc).__name__}: {exc}"
    diag["seconds"]=time.perf_counter()-start
    return fallback,diag
