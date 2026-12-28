"""Synthetic rolling-origin data. Forecasts use only information available at origin."""
from dataclasses import dataclass
import math
import numpy as np
from .network_data import generate_network
from .network import inputs, greedy, validate_network

@dataclass(frozen=True)
class State:
    upstream: dict
    zone: dict

@dataclass(frozen=True)
class Scenario:
    network: object
    initial: State
    arrivals: dict
    actual: dict
    forecasts: dict
    weeks: int

def generate_dynamic(n_skus=30,n_dcs=3,n_regions=5,seed=42,weeks=12):
    if not isinstance(weeks,int) or weeks<1: raise ValueError("weeks must be positive")
    base=generate_network(n_skus,n_dcs,n_regions,seed,weeks=12)
    validate_network(base); z=inputs(base)
    rng=np.random.default_rng(seed+1000)
    initial_plan=greedy(base,exclusive=True)
    zone={(r.sku,r.dc,r.area): int(r.cartons*.35)*z["carton"][r.sku]
          for r in initial_plan.placement.itertuples() if int(r.cartons*.35)>0}
    upstream={i:float(z["stock"][i]-sum(v for k,v in zone.items() if k[0]==i)) for i in z["I"]}
    rate=z["demand"]; keys=list(rate)
    # Calendar is known at every origin; random realized shocks are not.
    promo={(i,r,t):1+(.50 if (t+z["I"].index(i)%5)%6==0 else 0)
           for t in range(1,weeks+1) for i,r in keys}
    actual={t:{k:float(rng.poisson(rate[k]*promo[k+(t,)]*rng.uniform(.85,1.15)))
               for k in keys} for t in range(1,weeks+1)}
    forecasts={}
    for origin in range(1,weeks+1):
        levels={k:(4*rate[k]+sum(actual[p][k]/promo[k+(p,)] for p in range(1,origin)))/(4+origin-1) for k in keys}
        for t in range(origin,weeks+1):
            forecasts[origin,t]={k:float(round(levels[k]*promo[k+(t,)])) for k in keys}
    # Exogenous carton receipts every other week, fixed before simulation.
    arrivals={}
    for t in range(1,weeks+1):
        arrivals[t]={i: float(z["carton"][i]*math.ceil(.97*sum(rate[i,r]*promo[i,r,p]
              for r in z["R"] for p in range(t,min(t+2,weeks+1)))/z["carton"][i])) if t%2==1 else 0.
              for i in z["I"]}
    return Scenario(base,State(upstream,zone),arrivals,actual,forecasts,weeks)
