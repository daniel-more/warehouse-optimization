"""Pure formatting and table-preparation helpers for the Streamlit dashboard."""
import math
import numpy as np
import pandas as pd

COLORS = {"greedy": "#8092a3", "myopic": "#157c86", "rolling_4": "#355c9b"}
PALETTE = ["#157c86", "#355c9b", "#d39a42", "#7895ad", "#8c65a8", "#688a68"]
AREA_COLORS = {"manual": "#d39a42", "auto": "#157c86", "automated": "#157c86"}
COST_COLORS = {
    "inbound_cost": "#7895ad",
    "picking_cost": "#157c86",
    "outbound_cost": "#355c9b",
    "holding_cost": "#8c65a8",
    "shortage_cost": "#d39a42",
    "direct_cost": "#157c86",
}

POLICY_LABELS = {
    "S01_manual": "S01 Manual",
    "S02_greedy": "S02 Greedy",
    "S03_myopic_area": "S03 Myopic area",
    "S04_myopic_network": "S04 Myopic network",
    "S05_rolling_area": "S05 Rolling area",
    "S06_rolling_network": "S06 Rolling network",
    "L04_lagrangian_network": "L04 Lagrangian network",
    "greedy": "Greedy",
    "myopic": "Myopic (H=1)",
    "manual": "Manual",
    "abc": "ABC",
    "optimized": "Optimized",
    "sequential": "Sequential",
    "joint": "Joint network",
}

COMPONENT_LABELS = {
    "inbound_cost": "Inbound",
    "picking_cost": "Picking",
    "outbound_cost": "Outbound",
    "holding_cost": "Holding",
    "shortage_cost": "Shortage penalty",
    "direct_cost": "Direct operating cost",
}

MOVEMENT_LABELS = {
    "placed": "Placed in DC",
    "picked": "Picked for demand",
    "arrivals": "Upstream arrivals",
}

DEMAND_LABELS = {
    "forecast": "Forecast",
    "actual": "Actual demand",
    "unmet": "Unmet demand",
}


def _valid(v):
    return v is not None and pd.notna(v) and math.isfinite(float(v))


def money(v):
    return f"${float(v):,.0f}" if _valid(v) else "—"


def money_unit(v):
    return f"${float(v):,.2f}" if _valid(v) else "—"


def units(v):
    if not _valid(v):
        return "—"
    x = float(v)
    if abs(x - round(x)) < 1e-4:
        return f"{round(x):,}"
    return f"{x:,.1f}"


def pct(v, decimals=1):
    if not _valid(v):
        return "—"
    x = float(v)
    if abs(x) < 1e-6:
        x = 0.0
    return f"{100 * x:.{decimals}f}%"


def seconds_fmt(v):
    if not _valid(v):
        return "—"
    x = float(v)
    if x < 10:
        return f"{x:.2f} s"
    return f"{x:.1f} s"


def policy_label(method):
    if method in POLICY_LABELS:
        return POLICY_LABELS[method]
    text = str(method)
    if text.startswith("rolling_"):
        return text.replace("rolling_", "Rolling H=")
    return text.replace("_", " ").capitalize()


def component_label(name):
    return COMPONENT_LABELS.get(name, str(name).replace("_", " ").capitalize())


def labeled(df):
    out = df.copy()
    if "method" in out.columns:
        out["policy"] = out["method"].map(policy_label)
    return out


def clean_units_series(series):
    vals = pd.to_numeric(series, errors="coerce")
    if vals.dropna().empty:
        return vals
    near_int = np.isclose(vals.dropna(), np.rint(vals.dropna()), atol=1e-4)
    if bool(near_int.all()):
        return vals.round(0)
    return vals.round(1)


def baseline_row(df):
    if df is None or df.empty:
        return None
    if "method" in df.columns:
        base = df[df["method"].isin(["S02_greedy", "greedy"])]
        if not base.empty:
            return base.iloc[0]
    return df.iloc[0]


def format_delta_pct(value, base_value):
    if not (_valid(value) and _valid(base_value)) or abs(float(base_value)) < 1e-9:
        return "—"
    delta = 100.0 * (float(value) - float(base_value)) / float(base_value)
    if abs(delta) < 0.05:
        return "0.0%"
    return f"{delta:+.1f}%"


def prepare_comparison_table(df):
    """Build a display-ready policy summary table with crisp rounding and deltas."""
    x = labeled(df)

    out = pd.DataFrame(index=x.index)
    if "experiment" in x.columns:
        out["experiment"] = x["experiment"]
    if "capacity_pct" in x.columns:
        out["capacity_pct"] = pd.to_numeric(x["capacity_pct"], errors="coerce").round(0)
    if "policy" in x.columns:
        out["policy"] = x["policy"]

    if "objective" in x.columns:
        out["objective"] = pd.to_numeric(x["objective"], errors="coerce").round(0)
        if "method" in x.columns:
            group_cols = [c for c in ("experiment", "capacity_pct") if c in x.columns]
            deltas = pd.Series("—", index=x.index, dtype="object")
            groups = x.groupby(group_cols, sort=False) if group_cols else [(None, x)]
            for _, grp in groups:
                base = baseline_row(grp)
                if base is None or not _valid(base.get("objective")):
                    continue
                base_obj = float(base["objective"])
                base_method = base.get("method")
                for idx, row in grp.iterrows():
                    deltas.loc[idx] = (
                        "Baseline" if row["method"] == base_method else format_delta_pct(row["objective"], base_obj)
                    )
            out["vs_greedy"] = deltas
    for col in ("direct_cost", "shortage_cost", "picking_cost"):
        if col in x.columns and not (col == "picking_cost" and "direct_cost" in x.columns):
            out[col] = pd.to_numeric(x[col], errors="coerce").round(0)
    if "fill_rate" in x.columns:
        out["fill_rate_pct"] = (pd.to_numeric(x["fill_rate"], errors="coerce") * 100.0).round(1)
    if "unmet" in x.columns:
        out["unmet"] = clean_units_series(x["unmet"])
    if "fulfilled" in x.columns:
        out["fulfilled"] = clean_units_series(x["fulfilled"])
    if "cost_per_fulfilled" in x.columns:
        out["cost_per_fulfilled"] = pd.to_numeric(x["cost_per_fulfilled"], errors="coerce").round(2)
    elif "direct_cost" in x.columns and "fulfilled" in x.columns:
        ful = pd.to_numeric(x["fulfilled"], errors="coerce")
        dc = pd.to_numeric(x["direct_cost"], errors="coerce")
        out["cost_per_fulfilled"] = dc.div(ful.where(ful > 0)).round(2)
    if "auto_utilization" in x.columns:
        out["auto_util_pct"] = (pd.to_numeric(x["auto_utilization"], errors="coerce") * 100.0).round(1)
    if "planning_seconds" in x.columns:
        out["planning_seconds"] = pd.to_numeric(x["planning_seconds"], errors="coerce").round(1)
    if "mean_planning_gap" in x.columns:
        gap = pd.to_numeric(x["mean_planning_gap"], errors="coerce") * 100.0
        out["mean_gap_pct"] = gap.where(gap.abs() >= 1e-4, 0.0).round(1)
    if "heuristic_weeks" in x.columns:
        out["heuristic_weeks"] = pd.to_numeric(x["heuristic_weeks"], errors="coerce").round(0)
    return out.reset_index(drop=True)


def prepare_diagnostics_table(df):
    """Clean per-week solver diagnostics without raw duplicate columns or 16-digit floats."""
    x = labeled(df)
    out = pd.DataFrame(index=x.index)
    if "capacity_pct" in x.columns:
        out["capacity_pct"] = pd.to_numeric(x["capacity_pct"], errors="coerce").round(0)
    if "policy" in x.columns:
        out["policy"] = x["policy"]
    if "week" in x.columns:
        out["week"] = pd.to_numeric(x["week"], errors="coerce").round(0)
    if "source" in x.columns:
        out["source"] = x["source"].astype(str).str.capitalize()
    if "termination" in x.columns:
        out["termination"] = x["termination"].astype(str).replace({
            "optimal": "Optimal",
            "maxTimeLimit": "Time limit",
            "heuristic": "Heuristic",
        })
    if "seconds" in x.columns:
        out["seconds"] = pd.to_numeric(x["seconds"], errors="coerce").round(2)
    if "gap" in x.columns:
        gap = pd.to_numeric(x["gap"], errors="coerce") * 100.0
        out["gap_pct"] = gap.where(gap.isna() | (gap.abs() >= 1e-4), 0.0).round(2)
    for col in ("objective", "bound", "heuristic_objective"):
        if col in x.columns:
            out[col] = pd.to_numeric(x[col], errors="coerce").round(0)
    return out.reset_index(drop=True)


def prepare_network_sku_table(view):
    """Format SKU-DC-area allocation rows sorted by active movement first."""
    cols = [c for c in ("sku", "dc", "area", "opening", "placed", "picked", "ending") if c in view.columns]
    out = view[cols].copy()
    for c in ("opening", "placed", "picked", "ending"):
        if c in out.columns:
            out[c] = clean_units_series(out[c])
    sort_cols = [c for c in ("placed", "picked", "ending") if c in out.columns]
    if sort_cols:
        out = out.sort_values(sort_cols, ascending=False)
    return out.reset_index(drop=True)


def prepare_inventory_table(view):
    """Format SKU-week inventory ledger without internal helper or zero-residual columns."""
    cols = [c for c in ("week", "sku", "dc", "area", "opening", "arrivals", "placed", "picked", "ending") if c in view.columns]
    out = view[cols].copy()
    if "week" in out.columns:
        out["week"] = pd.to_numeric(out["week"], errors="coerce").round(0)
    for c in ("opening", "arrivals", "placed", "picked", "ending"):
        if c in out.columns:
            out[c] = clean_units_series(out[c])
    return out.reset_index(drop=True)


def prepare_jobs_table(jobs):
    """Format API job list with compact IDs, readable timestamps, and 1-decimal runtimes."""
    rows = []
    for j in jobs:
        created = str(j.get("created_at") or "")
        created_clean = created[:16].replace("T", " ") if len(created) >= 16 else created or "—"
        rt = j.get("runtime_seconds")
        rows.append({
            "job_id": str(j.get("id", ""))[:8],
            "name": j.get("name", ""),
            "status": str(j.get("status", "")).capitalize(),
            "created": created_clean,
            "runtime_seconds": round(float(rt), 1) if _valid(rt) else None,
        })
    return pd.DataFrame(rows)


def format_dataset_caption(cfg, kind):
    """Build a crisp single-line subtitle for the active dataset."""
    parts = []
    if "n_skus" in cfg:
        parts.append(f"{int(cfg['n_skus']):,} SKUs")
    if "n_dcs" in cfg:
        parts.append(f"{cfg['n_dcs']} DCs")
    if "n_regions" in cfg:
        parts.append(f"{cfg['n_regions']} regions")
    if "weeks" in cfg:
        parts.append(f"{cfg['weeks']} weeks")
    if "time_limit" in cfg:
        tl = float(cfg["time_limit"])
        parts.append(f"{tl:.0f}s limit" if tl.is_integer() else f"{tl:.1f}s limit")
    if "mip_gap" in cfg:
        parts.append(f"{100 * float(cfg['mip_gap']):.0f}% gap")
    if cfg.get("relax_future"):
        parts.append("LP lookahead (t≥1)")
    parts.append("Reference benchmark" if kind == "reference" else "Completed live experiment")
    return " · ".join(parts)
