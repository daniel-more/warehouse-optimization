"""Sparse eligible arcs; independent DC models; time-limited incumbent handling."""
from dataclasses import dataclass
import math, time
import pandas as pd
import pyomo.environ as pyo
from .data import AREAS
from .validation import validate_inputs, validate_solution
from .metrics import evaluate
from .baselines import allocate

@dataclass
class OptimizationResult:
    plan: pd.DataFrame
    diagnostics: pd.DataFrame

def build_model(items,caps,relax=False):
    data=items.set_index("sku")
    cs=caps.set_index("area")
    I=list(data.index)
    # Pre-eliminate ineligible arcs and those incapable of storing one carton.
    K={}
    for i,r in data.iterrows():
        for a in AREAS:
            if a=="auto" and not r.auto_eligible: continue
            ub=math.floor(min(r.stock,cs.loc[a,"volume_capacity"]/r.volume)/r.carton+1e-10)
            if ub>0 and r.demand>0: K[i,a]=ub
    by_i={i:[] for i in I};by_a={a:[] for a in AREAS}
    for i,a in K: by_i[i].append(a);by_a[a].append(i)
    d=data.demand.to_dict(); b=data.carton.to_dict(); v=data.volume.to_dict(); penalty=data.unmet_penalty.to_dict()
    cost={(i,a):float(data.loc[i,a+"_cost"]) for i,a in K}
    minutes={(i,a):float(data.loc[i,a+"_minutes"]) for i,a in K}
    m=pyo.ConcreteModel()
    m.I=pyo.Set(initialize=I);m.A=pyo.Set(initialize=list(AREAS))
    m.IA=pyo.Set(dimen=2,initialize=list(K))
    m.y=pyo.Var(m.IA,domain=pyo.UnitInterval if relax else pyo.Binary)
    m.k=pyo.Var(m.IA,domain=pyo.NonNegativeReals if relax else pyo.NonNegativeIntegers,
                bounds=lambda m,i,a:(0,K[i,a]))
    m.q=pyo.Var(m.IA,domain=pyo.NonNegativeReals,bounds=lambda m,i,a:(0,d[i]))
    m.u=pyo.Var(m.I,domain=pyo.NonNegativeReals,bounds=lambda m,i:(0,d[i]))
    m.exclusive=pyo.Constraint(m.I,rule=lambda m,i:sum(m.y[i,a] for a in by_i[i])<=1 if by_i[i] else pyo.Constraint.Skip)
    m.link=pyo.Constraint(m.IA,rule=lambda m,i,a:m.k[i,a]<=K[i,a]*m.y[i,a])
    m.nonempty=pyo.Constraint(m.IA,rule=lambda m,i,a:m.k[i,a]>=m.y[i,a])
    m.pick=pyo.Constraint(m.IA,rule=lambda m,i,a:m.q[i,a]<=b[i]*m.k[i,a])
    m.stock=pyo.Constraint(m.I,rule=lambda m,i:sum(b[i]*m.k[i,a] for a in by_i[i])<=float(data.loc[i,"stock"]) if by_i[i] else pyo.Constraint.Skip)
    m.demand=pyo.Constraint(m.I,rule=lambda m,i:sum(m.q[i,a] for a in by_i[i])+m.u[i]==d[i])
    m.space=pyo.Constraint(m.A,rule=lambda m,a:sum(v[i]*b[i]*m.k[i,a] for i in by_a[a])<=float(cs.loc[a,"volume_capacity"]) if by_a[a] else pyo.Constraint.Skip)
    m.time=pyo.Constraint(m.A,rule=lambda m,a:sum(minutes[i,a]*m.q[i,a] for i in by_a[a])<=float(cs.loc[a,"minute_capacity"]) if by_a[a] else pyo.Constraint.Skip)
    m.objective=pyo.Objective(expr=sum(cost[i,a]*m.q[i,a] for i,a in K)+sum(penalty[i]*m.u[i] for i in I))
    return m

def extract(m,items):
    dc=items.dc.iloc[0]; lookup=items.set_index("sku")
    rows=[]
    for i in m.I:
        active=[a for a in AREAS if (i,a) in m.IA and pyo.value(m.k[i,a])>1e-5]
        if len(active)>1: raise ValueError("More than one area")
        a=active[0] if active else "none"
        k=round(pyo.value(m.k[i,a])) if active else 0
        if active and abs(pyo.value(m.k[i,a])-k)>1e-5: raise ValueError("Noninteger solution")
        q=float(pyo.value(m.q[i,a])) if active else 0.
        p=k*int(lookup.loc[i,"carton"])
        rows.append(dict(dc=dc,sku=i,area=a,cartons=k,placed=p,picked=q,unmet=float(pyo.value(m.u[i]))))
    return pd.DataFrame(rows)

def _finite(x):
    try: return float(x) if math.isfinite(float(x)) else None
    except (TypeError,ValueError): return None

def optimize(skus,caps,time_limit=8.,mip_gap=.01,baseline=None):
    """Per-DC time budget, validated fallback. Never labels time-limit as optimal."""
    validate_inputs(skus,caps)
    if not math.isfinite(time_limit) or time_limit<=0 or not 0<=mip_gap<1: raise ValueError("Invalid solver settings")
    baseline=allocate(skus,caps,"greedy") if baseline is None else baseline
    validate_solution(skus,caps,baseline)
    plans=[]; diagnostics=[]
    for dc,items in skus.groupby("dc",sort=True):
        dc_caps=caps[caps.dc==dc]; fallback=baseline[baseline.dc==dc].copy()
        fallback_cost=evaluate(items,dc_caps,fallback)["objective"]
        start=time.perf_counter(); m=build_model(items,dc_caps); build=time.perf_counter()-start
        solver=pyo.SolverFactory("appsi_highs")
        if not solver.available(exception_flag=False): raise RuntimeError("Install pyomo and highspy")
        solver.options["time_limit"]=time_limit; solver.options["mip_rel_gap"]=mip_gap
        solver.options["threads"]=1
        start=time.perf_counter(); candidate=None; bound=None; solver_obj=None; error=None; term="solver_error"
        try:
            r=solver.solve(m,load_solutions=False)
            term=str(r.solver.termination_condition)
            bound=_finite(r.problem.lower_bound)
            if len(r.solution)>0:
                m.solutions.load_from(r)
                trial=extract(m,items)
                validate_solution(items,dc_caps,trial)
                solver_obj=evaluate(items,dc_caps,trial)["objective"]
                if not math.isclose(solver_obj,pyo.value(m.objective),rel_tol=1e-7,abs_tol=1e-5):
                    raise ValueError("Extracted objective mismatch")
                candidate=trial
        except Exception as exc:
            error=f"{type(exc).__name__}: {exc}"
            candidate=None; bound=None
        elapsed=time.perf_counter()-start
        accepted=candidate is not None and solver_obj<=fallback_cost+1e-6
        chosen=candidate if accepted else fallback
        chosen_obj=evaluate(items,dc_caps,chosen)["objective"]
        # Bound applies to the identical model; discard inconsistent numerical bounds.
        if bound is not None and bound>chosen_obj+1e-5: bound=None
        gap=max(0.,chosen_obj-bound)/max(abs(chosen_obj),1e-9) if bound is not None else None
        diagnostics.append({"dc":dc,"termination":term,"source":"milp" if accepted else "greedy_fallback",
                            "incumbent_objective":solver_obj,"chosen_objective":chosen_obj,"best_bound":bound,
                            "relative_gap":gap,"build_seconds":build,"solve_seconds":elapsed,
                            "variables":m.nvariables(),"constraints":m.nconstraints(),"eligible_arcs":len(m.IA),
                            "error":error})
        plans.append(chosen)
    plan=pd.concat(plans,ignore_index=True).sort_values(["dc","sku"]).reset_index(drop=True)
    validate_solution(skus,caps,plan)
    return OptimizationResult(plan,pd.DataFrame(diagnostics))
