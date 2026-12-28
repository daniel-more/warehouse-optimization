from dataclasses import replace
import numpy as np
import pandas as pd
import pytest
from warehouse_optimizer.network_data import generate_network
from warehouse_optimizer.network import (validate_network,validate_plan,sequential_restrictions,
    greedy,solve_network,compare_network,metrics,NetworkPlan)
from warehouse_optimizer.pipeline import run

@pytest.fixture
def case():
    return generate_network(5,2,3,seed=11)

def test_normalized_source(case):
    assert len(case.sku_master)==5
    assert len(case.available_inventory)==5
    assert len(case.demand_forecast)==15
    assert "dc" not in case.available_inventory and "dc" not in case.demand_forecast
    assert validate_network(case)
    for name,t in case.tables().items():
        pd.testing.assert_frame_equal(t,generate_network(5,2,3,seed=11).tables()[name])

def test_sequential_quota(case):
    rest=sequential_restrictions(case)
    for row in case.available_inventory.itertuples():
        assert sum(v for (i,j),v in rest.stock_quota.items() if i==row.sku)<=row.stock
    assert len(rest.dc_for_region)==15
    assert validate_plan(case,greedy(case,restrictions=rest),restrictions=rest)

@pytest.mark.parametrize("exclusive",[True,False])
def test_joint_valid_and_noninferior(case,exclusive):
    plans,d,r=compare_network(case,exclusive,time_limit=5,mip_gap=0)
    assert validate_plan(case,plans["sequential"],exclusive,r)
    assert validate_plan(case,plans["joint"],exclusive)
    assert metrics(case,plans["joint"])["objective"]<=metrics(case,plans["sequential"])["objective"]+1e-5
    assert d.source.eq("milp").all()
    assert d.termination.eq("optimal").all()
    assert np.allclose(d.relative_gap,0,atol=1e-6)

def test_shared_stock_rejected(case):
    p=greedy(case)
    i=case.sku_master.iloc[0].sku;b=case.sku_master.iloc[0].carton
    stock=case.available_inventory.set_index("sku").loc[i,"stock"]
    # Excess inventory across two individually plausible placements.
    pl=pd.DataFrame([(i,j,"manual",int(stock//b)+1,(int(stock//b)+1)*b) for j in case.dc_master.dc],
                    columns=p.placement.columns)
    bad=NetworkPlan(pl,p.flows.iloc[:0],case.demand_forecast.rename(columns={"demand":"unmet"}))
    with pytest.raises(ValueError,match="Shared stock"):validate_plan(case,bad)

def test_ineligible_rejected(case):
    p=greedy(case); params=case.sku_dc_area_parameters.copy()
    if p.placement.empty: pytest.skip("no placements")
    row=p.placement.iloc[0]
    params.loc[(params.sku==row.sku)&(params.dc==row.dc)&(params.area==row.area),"eligible"]=False
    with pytest.raises(ValueError,match="Ineligible"):validate_plan(replace(case,sku_dc_area_parameters=params),p)

def test_demand_balance_rejected(case):
    p=greedy(case);u=p.unmet.copy();u.loc[0,"unmet"]+=1
    with pytest.raises(ValueError,match="Demand balance"):validate_plan(case,NetworkPlan(p.placement,p.flows,u))

def test_zero_stock_and_capacity(case):
    s=replace(case,available_inventory=case.available_inventory.assign(stock=0),
              dc_area_capacity=case.dc_area_capacity.assign(volume_capacity=0.,minute_capacity=0.))
    p,d=solve_network(s,time_limit=3)
    assert validate_plan(s,p)
    assert metrics(s,p)["picked"]==0

def test_invalid_inputs(case):
    with pytest.raises(ValueError,match="duplicate"):validate_network(replace(case,available_inventory=pd.concat([case.available_inventory,case.available_inventory.iloc[:1]])))
    with pytest.raises(ValueError,match="Incomplete"):validate_network(replace(case,demand_forecast=case.demand_forecast.iloc[1:]))

def test_fallback(case,monkeypatch):
    import warehouse_optimizer.network as n
    class ErrorSolver:
        options={}
        def available(self,exception_flag=False):return True
        def solve(self,*args,**kwargs):raise RuntimeError("test error")
    monkeypatch.setattr(n.pyo,"SolverFactory",lambda _:ErrorSolver())
    p,d=solve_network(case)
    assert d["source"]=="validated_fallback" and "test error" in d["error"]
    assert validate_plan(case,p)

def test_cli_network(tmp_path):
    m,d=run(dict(mode="network",n_skus=4,n_dcs=2,n_regions=2,time_limit=3),tmp_path)
    assert set(m.method)=={"sequential","joint"}
    assert (tmp_path/"available_inventory.csv").exists() and (tmp_path/"joint_flows.csv").exists()
    assert (tmp_path/"run_manifest.json").exists()

def test_known_two_dc_regional_optimum():
    s=generate_network(1,2,2,42)
    sku=s.sku_master.sku.iloc[0]
    s=replace(s,sku_master=s.sku_master.assign(volume=1.,carton=6,unmet_penalty=20.),
              available_inventory=s.available_inventory.assign(stock=12),
              demand_forecast=s.demand_forecast.assign(demand=6),
              dc_area_capacity=s.dc_area_capacity.assign(volume_capacity=20.,minute_capacity=20.),
              sku_dc_area_parameters=s.sku_dc_area_parameters.assign(eligible=True,pick_cost=1.,pick_minutes=1.),
              inbound_cost=s.inbound_cost.assign(cost=.5),
              outbound_cost=s.outbound_cost.assign(cost=[.1,4.,4.,.1]))
    p,d=solve_network(s,time_limit=5,mip_gap=0)
    assert validate_plan(s,p)
    assert d["source"]=="milp"
    assert np.isclose(metrics(s,p)["objective"],19.2)
    assert p.placement.groupby("dc").placed.sum().to_dict()=={"DC01":6,"DC02":6}
    assert p.flows.groupby(["dc","region"]).picked.sum().to_dict()=={("DC01","R01"):6.,("DC02","R02"):6.}
