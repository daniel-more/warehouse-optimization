import numpy as np
import pandas as pd
import pytest
from warehouse_optimizer.data import generate
from warehouse_optimizer.baselines import allocate
from warehouse_optimizer.optimization import optimize,build_model
from warehouse_optimizer.validation import validate_solution,validate_inputs
from warehouse_optimizer.metrics import evaluate
from warehouse_optimizer.pipeline import run

@pytest.fixture
def case():
    return generate(12,2,7)

def test_data_repeatability(case):
    other=generate(12,2,7)
    pd.testing.assert_frame_equal(case.skus,other.skus)
    pd.testing.assert_frame_equal(case.history,other.history)
    assert validate_inputs(case.skus,case.capacities)
    assert len(case.history)==12*2*12

@pytest.mark.parametrize("method",["manual","abc","greedy"])
def test_baselines(case,method):
    p=allocate(case.skus,case.capacities,method)
    assert validate_solution(case.skus,case.capacities,p)

def test_bad_plan(case):
    p=allocate(case.skus,case.capacities)
    p.loc[0,"picked"]=p.loc[0,"placed"]+1000
    with pytest.raises(ValueError): validate_solution(case.skus,case.capacities,p)

def test_duplicate_input(case):
    with pytest.raises(ValueError):
        validate_inputs(pd.concat([case.skus,case.skus.iloc[:1]]),case.capacities)

def test_milp_noninferior(case):
    b=allocate(case.skus,case.capacities)
    r=optimize(case.skus,case.capacities,time_limit=5,mip_gap=0,baseline=b)
    assert validate_solution(case.skus,case.capacities,r.plan)
    assert evaluate(case.skus,case.capacities,r.plan)["objective"]<=evaluate(case.skus,case.capacities,b)["objective"]+1e-5
    assert r.diagnostics.source.eq("milp").all()
    assert r.diagnostics.termination.eq("optimal").all()
    assert np.allclose(r.diagnostics.relative_gap,0,atol=1e-6)

def test_all_ineligible_zero_capacity(case):
    data=case.skus.copy();data.auto_eligible=False
    caps=case.capacities.copy();caps[["volume_capacity","minute_capacity"]]=0.
    r=optimize(data,caps,time_limit=3)
    assert r.plan.picked.sum()==0
    assert validate_solution(data,caps,r.plan)

def test_pipeline(tmp_path):
    met,diag=run({"n_skus":6,"n_dcs":1,"seed":2,"time_limit":3},tmp_path)
    assert len(met)==4
    assert (tmp_path/"run_manifest.json").exists()
    assert (tmp_path/"allocation_optimized.csv").exists()

def test_time_limit_fallback(case):
    b=allocate(case.skus,case.capacities)
    r=optimize(case.skus,case.capacities,time_limit=.000001,baseline=b)
    assert validate_solution(case.skus,case.capacities,r.plan)
    assert evaluate(case.skus,case.capacities,r.plan)["objective"]<=evaluate(case.skus,case.capacities,b)["objective"]+1e-5

def test_solver_error_fallback(case,monkeypatch):
    import warehouse_optimizer.optimization as engine
    class FailingSolver:
        options={}
        def available(self,exception_flag=False): return True
        def solve(self,*args,**kwargs): raise RuntimeError("simulated solver failure")
    monkeypatch.setattr(engine.pyo,"SolverFactory",lambda _:FailingSolver())
    b=allocate(case.skus,case.capacities)
    r=engine.optimize(case.skus,case.capacities,baseline=b)
    assert r.diagnostics.source.eq("greedy_fallback").all()
    assert r.diagnostics.error.str.contains("simulated solver failure").all()
    pd.testing.assert_frame_equal(r.plan,b)
