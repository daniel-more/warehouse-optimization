from functools import partial
import pandas as pd
import pytest
from warehouse_optimizer.dynamic_data import generate_dynamic
from warehouse_optimizer.network import inputs
from warehouse_optimizer.strategies import (automation_capacity,rule_targets,rule_placement,
    compare_strategies,plan_policy,POLICIES)
from warehouse_optimizer.inventory_state import transition
from warehouse_optimizer.dynamic_optimization import greedy_week

@pytest.fixture(scope="module")
def scenario():return generate_dynamic(6,3,5,42,4)

def test_capacity_only_changes_automation_minutes(scenario):
    changed=automation_capacity(scenario,80)
    assert changed.initial is scenario.initial and changed.actual is scenario.actual
    assert changed.forecasts is scenario.forecasts and changed.arrivals is scenario.arrivals
    a=scenario.network.dc_area_capacity;b=changed.network.dc_area_capacity
    pd.testing.assert_series_equal(a.volume_capacity,b.volume_capacity)
    assert (b.loc[b.area=="auto","minute_capacity"].to_numpy()==a.loc[a.area=="auto","minute_capacity"].to_numpy()*.8).all()
    pd.testing.assert_series_equal(a.loc[a.area=="manual","minute_capacity"],b.loc[b.area=="manual","minute_capacity"])

def test_rules_cartons_and_feasibility(scenario):
    z=inputs(scenario.network);s=scenario.initial;a=scenario.arrivals[1];d=scenario.forecasts[1,1]
    cap=rule_targets(z,s,a,d);assert cap==rule_targets(z,s,a,d)
    for i in z["I"]: assert sum(cap[i,j] for j in z["J"])<=s.upstream[i]+a[i]+1e-5
    for manual in (True,False):
        placed=rule_placement(z,s,a,cap,True,manual)
        assert all(a=="manual" for i,j,a in placed) if manual else True
        assert all(sum(v for k,v in placed.items() if k[:2]==ij)<=q for ij,q in cap.items())
        p=greedy_week(z,s,a,d,True,fixed=placed)
        transition(z,s,a,d,p)

def test_area_milp_respects_rule_quota(scenario):
    z=inputs(scenario.network);a=[scenario.arrivals[1]];d=[scenario.forecasts[1,1]]
    cap=rule_targets(z,scenario.initial,a[0],d[0])
    plans,diag=plan_policy(z,scenario.initial,a,d,"area",exclusive=True,zone_holding=.06,upstream_holding=.02,time_limit=.4,mip_gap=.03)
    assert all(sum(v for k,v in plans[0].placed.items() if k[:2]==ij)<=q+1e-5 for ij,q in cap.items())

def test_six_policies_matched_demand_and_inventory(scenario):
    progress=[]
    tables=compare_strategies(
        scenario,
        time_limit=.3,
        progress=lambda method, week, total: progress.append(
            (method, week, total)))
    c=tables["comparison"];assert list(c.method)==[p[0] for p in POLICIES]
    assert c.demand.nunique()==1 and len(c)==6
    assert (abs(c.fulfilled+c.unmet-c.demand)<1e-5).all()
    assert (abs(c.direct_cost+c.shortage_cost-c.objective)<1e-5).all()
    inv=tables["inventory"]
    assert (inv.loc[(inv.method=="S01_manual")&(inv.area=="auto"),"placed"]==0).all()
    assert len(tables["weekly"])==24
    assert len(progress)==len(POLICIES)*scenario.weeks
    assert progress[0]==(POLICIES[0][0],1,scenario.weeks)
    assert (tables["utilization"].minutes_used<=tables["utilization"].minute_capacity+1e-5).all()
    # no cross-policy leakage: the initial state is unchanged
    first=inv[inv.week==1].pivot(index=["sku","dc","area"],columns="method",values="opening")
    assert (first.nunique(axis=1)==1).all()
