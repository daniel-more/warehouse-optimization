"""MILP placement over a forecast window; LP recourse for actual dispatch."""
import math,time
import pyomo.environ as pyo
from .inventory_state import Plan,transition,TOL
from .optimization import _finite

def greedy_week(z,state,arrivals,demand,exclusive=True,fixed=None):
    """Cost-ranked myopic heuristic; fixed placement means dispatch only."""
    I,R=z["I"],z["R"]; arcs=[k for k,v in z["eligible"].items() if v]
    arcs_by_i={i:[] for i in I}
    for k in arcs:arcs_by_i[k[0]].append(k)
    placed={} if fixed is None else dict(fixed)
    placed_by_i={i:0. for i in I}
    for k,v in placed.items():placed_by_i[k[0]]+=v
    qty={k:state.zone.get(k,0)+placed.get(k,0) for k in arcs}
    stock={i:state.upstream[i]+arrivals[i]-placed_by_i[i] for i in I}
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
            for k in arcs_by_i[i]:
                _,j,a=k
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

def build_model(z,state,arrivals,forecasts,exclusive=True,zone_holding=.06,upstream_holding=.02,fixed=None,placement_caps=None,relax_future=False):
    """Forecasts/arrivals indexed 0..H-1, fixed allowed for one-week LP."""
    H=len(forecasts); A=[k for k,v in z["eligible"].items() if v]; I=z["I"];R=z["R"]
    by_i={i:[] for i in I}; by_area={k:[] for k in z["space"]}
    by_dc={(i,j):[] for i in I for j in z["J"]}
    for k in A:
        by_i[k[0]].append(k); by_area[k[1:]].append(k); by_dc[k[0],k[1]].append(k)
    cum_supply={}
    for t in range(H):
        for i in I:
            cum_supply[t,i]=(state.upstream[i] if t==0 else cum_supply[t-1,i])+arrivals[t][i]
    cum_cap=None
    if placement_caps is not None:
        cum_cap={}
        for t in range(H):
            for ij,q in placement_caps[t].items():
                cum_cap[t,ij]=(0. if t==0 else cum_cap[t-1,ij])+q
    rem_dem={}
    for t in range(H-1,-1,-1):
        for i in I:
            wk_dem=sum(forecasts[t][i,r] for r in R)
            rem_dem[t,i]=wk_dem+(0. if t==H-1 else rem_dem[t+1,i])
    can_bound_by_demand=(fixed is None and zone_holding>=upstream_holding)
    K_ub={}; M_pre={}
    for t in range(H):
        for k in A:
            i,j,a=k; b=z["carton"][i]; init_k=state.zone.get(k,0.)
            space_ub=z["space"][j,a]/z["vol"][i]
            if fixed is not None:
                K_ub[t,k]=fixed.get(k,0.)/b
                M_pre[t,k]=init_k+fixed.get(k,0.)
                continue
            cap_t=placement_caps[t][i,j] if placement_caps is not None else cum_supply[t,i]
            cum_cap_t=cum_cap[t,(i,j)] if cum_cap is not None else cum_supply[t,i]
            k_ub=max(0,math.floor((min(space_ub,cum_supply[t,i],cap_t)+TOL)/b))
            m_phys=min(space_ub,init_k+min(cum_supply[t,i],cum_cap_t))
            if can_bound_by_demand and z["inbound"][i,j]>=0:
                max_pick_rem=(H-t)*(z["minutes"][j,a]/z["time"][k])
                useful_rem=min(rem_dem[t,i],max_pick_rem)
                k_dem_ub=math.ceil(max(0.,useful_rem-TOL)/b)
                k_ub=min(k_ub,k_dem_ub)
                m_opt=max(init_k,useful_rem+b)
                m_phys=min(m_phys,m_opt)
            K_ub[t,k]=k_ub
            prev_ub=init_k if t==0 else M_pre[t-1,k]
            M_pre[t,k]=max(init_k,min(m_phys,prev_ub+k_ub*b))

    m=pyo.ConcreteModel();m.T=pyo.RangeSet(0,H-1);m.A=pyo.Set(dimen=3,initialize=A);m.I=pyo.Set(initialize=I);m.R=pyo.Set(initialize=R)
    def k_domain(m,t,i,j,a):
        if fixed is not None or (relax_future and t>=1):return pyo.NonNegativeReals
        return pyo.NonNegativeIntegers
    m.K=pyo.Var(m.T,m.A,domain=k_domain,bounds=lambda m,t,i,j,a:(0,K_ub[t,(i,j,a)]))
    m.Q=pyo.Var(m.T,m.A,m.R,domain=pyo.NonNegativeReals,
                bounds=lambda m,t,i,j,a,r:(0,min(forecasts[t][i,r],z["minutes"][j,a]/z["time"][i,j,a],M_pre[t,(i,j,a)])))
    m.E=pyo.Var(m.T,m.A,domain=pyo.NonNegativeReals,bounds=lambda m,t,i,j,a:(0,M_pre[t,(i,j,a)]))
    m.B=pyo.Var(m.T,m.I,domain=pyo.NonNegativeReals,bounds=lambda m,t,i:(0,cum_supply[t,i]))
    m.U=pyo.Var(m.T,m.I,m.R,domain=pyo.NonNegativeReals,bounds=lambda m,t,i,r:(0,forecasts[t][i,r]))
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
        dual_pairs=[(i,j,tuple(aa)) for (i,j),aa in by_dc.items() if len(aa)==2]
        t_excl=[0] if relax_future else list(range(H))
        y_keys=[]; pair_keys=[]
        for t in t_excl:
            for i,j,(k0,k1) in dual_pairs:
                if t==0:
                    s0=state.zone.get(k0,0.)>TOL; s1=state.zone.get(k1,0.)>TOL
                    if s0 and not s1:
                        m.K[0,k1].fix(0); continue
                    if s1 and not s0:
                        m.K[0,k0].fix(0); continue
                # Only need binary indicators when both areas can have positive pre-pick stock.
                if M_pre[t,k0]<=TOL and (t==0 or M_pre[t-1,k0]<=TOL):continue
                if M_pre[t,k1]<=TOL and (t==0 or M_pre[t-1,k1]<=TOL):continue
                y0=(t,*k0); y1=(t,*k1)
                y_keys.extend((y0,y1)); pair_keys.append((t,k0,k1,y0,y1))
        m.Y_idx=pyo.Set(dimen=4,initialize=y_keys)
        m.Y=pyo.Var(m.Y_idx,domain=pyo.Binary)
        m.link=pyo.ConstraintList(); m.one=pyo.ConstraintList()
        for t,k0,k1,y0,y1 in pair_keys:
            b=z["carton"][k0[0]]
            m.link.add(pre(t,k0)<=M_pre[t,k0]*m.Y[y0])
            m.link.add(pre(t,k1)<=M_pre[t,k1]*m.Y[y1])
            if K_ub[t,k0]>0 and b*K_ub[t,k0]<M_pre[t,k0]-TOL:
                m.link.add(m.K[t,k0]<=K_ub[t,k0]*m.Y[y0])
            if K_ub[t,k1]>0 and b*K_ub[t,k1]<M_pre[t,k1]-TOL:
                m.link.add(m.K[t,k1]<=K_ub[t,k1]*m.Y[y1])
            m.one.add(m.Y[y0]+m.Y[y1]<=1)
    if fixed is not None:
        if H!=1:raise ValueError("Fixed placement only for one-week dispatch")
        for k in A:m.K[0,k].fix(fixed.get(k,0.)/z["carton"][k[0]])
    m.obj=pyo.Objective(expr=sum(sum(z["inbound"][k[:2]]*z["carton"][k[0]]*m.K[t,k]+zone_holding*m.E[t,k]+sum((z["pick"][k]+z["outbound"][k[1],r])*m.Q[t,k,r] for r in R) for k in A)+sum(upstream_holding*m.B[t,i]+sum(z["penalty"][i]*m.U[t,i,r] for r in R) for i in I) for t in m.T))
    return m

def _apply_warmstart(m,z,fallback,states):
    """Load a validated fallback plan as a MIP start if it fits model bounds."""
    def assign(var,val):
        if var.fixed:
            return abs(pyo.value(var)-val)<=TOL
        lb,ub=var.bounds
        if (lb is not None and val<lb-TOL) or (ub is not None and val>ub+TOL):
            return False
        if lb is not None:val=max(lb,val)
        if ub is not None:val=min(ub,val)
        var.value=val
        return True
    for t,p in enumerate(fallback):
        st_prev=states[t]; st_next=states[t+1]
        for k in m.A:
            if not assign(m.K[t,k],round(p.placed.get(k,0.)/z["carton"][k[0]])):return False
            if not assign(m.E[t,k],st_next.zone.get(k,0.)):return False
            for r in m.R:
                if not assign(m.Q[t,k,r],p.picked.get((*k,r),0.)):return False
        for i in m.I:
            if not assign(m.B[t,i],st_next.upstream[i]):return False
            for r in m.R:
                if not assign(m.U[t,i,r],p.unmet[i,r]):return False
    if hasattr(m,"Y"):
        for key in m.Y_idx:
            t=key[0]; k=key[1:]
            pre_val=states[t].zone.get(k,0.)+fallback[t].placed.get(k,0.)
            m.Y[key].value=1 if pre_val>TOL else 0
    return True

def solve_window(z,state,arrivals,forecasts,exclusive=True,zone_holding=.06,upstream_holding=.02,time_limit=2.,mip_gap=.03,fixed=None,heuristic_only=False,placement_caps=None,fallback_plans=None,relax_future=False):
    kwargs=dict(exclusive=exclusive,zone_holding=zone_holding,upstream_holding=upstream_holding)
    def evaluate(plans):
        s=state;total=0.
        for t,p in enumerate(plans):
            s,met,_,_=transition(z,s,arrivals[t],forecasts[t],p,**kwargs);total+=met["objective"]
        return total
    s=state;fallback=[];states=[state]
    for t,d in enumerate(forecasts):
        p=(fallback_plans[t] if fallback_plans is not None else
           greedy_week(z,s,arrivals[t],d,exclusive,fixed if t==0 else None))
        s,_,_,_=transition(z,s,arrivals[t],d,p,**kwargs);fallback.append(p);states.append(s)
    def check_caps(plans):
        if placement_caps is None:return
        for t,p in enumerate(plans):
            by_ij={}
            for k,v in p.placed.items():by_ij[k[:2]]=by_ij.get(k[:2],0.)+v
            for ij,q in placement_caps[t].items():
                if by_ij.get(ij,0.)>q+TOL:
                    raise ValueError("Rule-based DC quota exceeded")
    check_caps(fallback)
    base=evaluate(fallback);diag=dict(source="greedy",termination="heuristic",objective=base,bound=None,gap=None,seconds=0.,heuristic_objective=base)
    if heuristic_only:return fallback,diag
    start=time.perf_counter()
    try:
        m=build_model(z,state,arrivals,forecasts,exclusive,zone_holding,upstream_holding,fixed,placement_caps,relax_future=relax_future)
        solver=pyo.SolverFactory("appsi_highs");solver.options.update(time_limit=time_limit,mip_rel_gap=mip_gap,threads=1)
        use_warmstart=(fixed is None and _apply_warmstart(m,z,fallback,states))
        result=solver.solve(m,load_solutions=False,warmstart=use_warmstart)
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
            if not relax_future:
                check_caps(plans)
                val=evaluate(plans)
                if abs(val-pyo.value(m.obj))>max(1e-4,abs(val)*1e-7):raise ValueError("Model objective/accounting mismatch")
                if val<=base+TOL:
                    fallback=plans;diag.update(source="solver",objective=val)
            else:
                # Future weeks are relaxed continuous approximations; validate committed week 0 strictly.
                check_caps(plans[:1])
                transition(z,state,arrivals[0],forecasts[0],plans[0],**kwargs)
                val=float(pyo.value(m.obj))
                if val<=base+TOL:
                    fallback=plans;diag.update(source="solver",objective=val)
        if diag["bound"] is not None:diag["gap"]=max(0.,diag["objective"]-diag["bound"])/max(1.,abs(diag["objective"]))
    except Exception as exc:
        diag["termination"]=f"fallback: {type(exc).__name__}: {exc}"
    diag["seconds"]=time.perf_counter()-start
    return fallback,diag
