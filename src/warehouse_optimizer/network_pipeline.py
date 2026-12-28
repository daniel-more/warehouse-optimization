"""Network mode: persist normalized inputs, route/stock stage-1 assumptions, and validated outputs."""
import json
import platform
from importlib.metadata import version
from pathlib import Path

import pandas as pd

from .network import (
    compare_network,
    metrics,
    utilization,
    validate_network,
    validate_plan,
)
from .network_data import generate_network


def run_network(config, output):
    allowed = {
        "mode", "n_skus", "n_dcs", "n_regions", "seed", "weeks", "exclusive",
        "time_limit", "mip_gap"
    }
    if set(config) - allowed:
        raise ValueError(f"Unknown config: {set(config)-allowed}")
    if type(config.get("exclusive", True)) is not bool:
        raise ValueError("exclusive must be Boolean")
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    s = generate_network(
        **{
            k: v
            for k, v in config.items()
            if k in {"n_skus", "n_dcs", "n_regions", "seed", "weeks"}
        })
    validate_network(s)
    exclusive = config.get("exclusive", True)
    plans, diags, restrictions = compare_network(s, exclusive,
                                                 config.get("time_limit", 10),
                                                 config.get("mip_gap", .01))
    for name, table in s.tables().items():
        table.to_csv(out / f"{name}.csv", index=False)
    pd.DataFrame([(i, r, j)
                  for (i, r), j in restrictions.dc_for_region.items()],
                 columns=["sku", "region",
                          "dc"]).to_csv(out / "sequential_route.csv",
                                        index=False)
    pd.DataFrame([(i, j, v) for (i, j), v in restrictions.stock_quota.items()],
                 columns=["sku", "dc", "stock_quota"
                          ]).to_csv(out / "sequential_stock_quota.csv",
                                    index=False)
    rows = []
    u = []
    for method, p in plans.items():
        validate_plan(s, p, exclusive,
                      restrictions if method == "sequential" else None)
        for table in ["placement", "flows", "unmet"]:
            getattr(p, table).to_csv(out / f"{method}_{table}.csv",
                                     index=False)
        rows.append({"method": method, **metrics(s, p)})
        util = utilization(s, p)
        util.insert(0, "method", method)
        u.append(util)
    comparison = pd.DataFrame(rows)
    comparison.to_csv(out / "comparison.csv", index=False)
    pd.concat(u, ignore_index=True).to_csv(out / "utilization.csv",
                                           index=False)
    diags.to_csv(out / "solver_diagnostics.csv", index=False)
    manifest = {
        "config": config,
        "versions": {
            "python": platform.python_version(),
            "pyomo": version("pyomo"),
            "highspy": version("highspy")
        },
        "metrics": rows,
        "solver_diagnostics": json.loads(diags.to_json(orient="records"))
    }
    (out / "run_manifest.json"
     ).write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n")
    return comparison, diags
