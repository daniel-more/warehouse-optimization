"""Chart and table rendering for synthetic reference runs and completed API jobs."""
import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st

from .formatting import (
    AREA_COLORS as AREA,
    COLORS,
    COST_COLORS as COST,
    DEMAND_LABELS,
    MOVEMENT_LABELS,
    PALETTE,
    baseline_row,
    component_label,
    labeled,
    money,
    money_unit,
    pct,
    policy_label as label,
    prepare_comparison_table,
    prepare_diagnostics_table,
    prepare_inventory_table,
    prepare_network_sku_table,
    seconds_fmt,
    units as number,
)


def _column_config(df, mapping):
    return {k: v for k, v in mapping.items() if k in df.columns}


def comparison_column_config(df):
    return _column_config(df, {
        "experiment": st.column_config.TextColumn("Experiment"),
        "capacity_pct": st.column_config.NumberColumn("Auto cap", format="%d%%"),
        "policy": st.column_config.TextColumn("Policy"),
        "objective": st.column_config.NumberColumn("Objective ($)", format="localized"),
        "vs_greedy": st.column_config.TextColumn("vs. Greedy"),
        "direct_cost": st.column_config.NumberColumn("Direct cost ($)", format="localized"),
        "picking_cost": st.column_config.NumberColumn("Picking cost ($)", format="localized"),
        "shortage_cost": st.column_config.NumberColumn("Shortage penalty ($)", format="localized"),
        "fill_rate_pct": st.column_config.NumberColumn("Fill rate", format="%.1f%%"),
        "unmet": st.column_config.NumberColumn("Unmet units", format="localized"),
        "fulfilled": st.column_config.NumberColumn("Fulfilled units", format="localized"),
        "cost_per_fulfilled": st.column_config.NumberColumn("Cost / unit", format="$%.2f"),
        "auto_util_pct": st.column_config.NumberColumn("Auto util.", format="%.1f%%"),
        "planning_seconds": st.column_config.NumberColumn("Plan time", format="%.1f s"),
        "mean_gap_pct": st.column_config.NumberColumn("Mean gap", format="%.1f%%"),
        "heuristic_weeks": st.column_config.NumberColumn("Heuristic wks", format="%d"),
    })


def diagnostics_column_config(df):
    return _column_config(df, {
        "capacity_pct": st.column_config.NumberColumn("Auto cap", format="%d%%"),
        "policy": st.column_config.TextColumn("Policy"),
        "week": st.column_config.NumberColumn("Week", format="%d"),
        "source": st.column_config.TextColumn("Source"),
        "termination": st.column_config.TextColumn("Status"),
        "seconds": st.column_config.NumberColumn("Runtime", format="%.2f s"),
        "gap_pct": st.column_config.NumberColumn("MIP gap", format="%.2f%%"),
        "objective": st.column_config.NumberColumn("Objective ($)", format="localized"),
        "bound": st.column_config.NumberColumn("Lower bound ($)", format="localized"),
        "heuristic_objective": st.column_config.NumberColumn("Fallback ($)", format="localized"),
    })


def units_column_config(df):
    return _column_config(df, {
        "week": st.column_config.NumberColumn("Week", format="%d"),
        "sku": st.column_config.TextColumn("SKU"),
        "dc": st.column_config.TextColumn("DC"),
        "area": st.column_config.TextColumn("Area"),
        "opening": st.column_config.NumberColumn("Opening", format="localized"),
        "arrivals": st.column_config.NumberColumn("Arrivals", format="localized"),
        "placed": st.column_config.NumberColumn("Placed", format="localized"),
        "picked": st.column_config.NumberColumn("Picked", format="localized"),
        "ending": st.column_config.NumberColumn("Ending", format="localized"),
    })


def graph(fig, key, y_kind=None, unified_hover=False, multi_series=True):
    layout = dict(
        template="plotly_white",
        height=340,
        margin=dict(l=20, r=20, t=30, b=30),
        font=dict(color="#24394a", size=12),
        legend=dict(orientation="h", y=-0.22, title_text=""),
        paper_bgcolor="#ffffff",
        plot_bgcolor="#ffffff",
    )
    if unified_hover:
        layout["hovermode"] = "x unified"
    fig.update_layout(**layout)
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(gridcolor="#e8edf2", zeroline=False)
    prefix = "%{x} · %{fullData.name}: " if multi_series else "%{x}: "
    if y_kind == "money":
        fig.update_yaxes(tickprefix="$", tickformat=",.0f")
        fig.update_traces(
            hovertemplate="$%{y:,.0f}" if unified_hover else f"{prefix}$%{{y:,.0f}}<extra></extra>"
        )
    elif y_kind == "percent":
        fig.update_yaxes(ticksuffix="%")
        fig.update_traces(
            hovertemplate="%{y:.1f}%" if unified_hover else f"{prefix}%{{y:.1f}}%<extra></extra>"
        )
    elif y_kind == "units":
        fig.update_yaxes(tickformat=",.0f")
        fig.update_traces(
            hovertemplate="%{y:,.0f}" if unified_hover else f"{prefix}%{{y:,.0f}}<extra></extra>"
        )
    elif y_kind == "seconds":
        fig.update_yaxes(ticksuffix=" s")
        fig.update_traces(
            hovertemplate="%{y:.2f} s" if unified_hover else f"{prefix}%{{y:.2f}} s<extra></extra>"
        )
    st.plotly_chart(fig, width="stretch", key=key, config={"displaylogo": False})


def display(df, **kwargs):
    st.dataframe(df, hide_index=True, width="stretch", **kwargs)


def require(ds, filename):
    df = ds.table(filename)
    if df is None or df.empty:
        st.info("This output is not available for the selected experiment. Select a completed dynamic scenario for this view.")
        return None
    return df


def select_policy(df, key):
    return st.selectbox("Policy", df.method.drop_duplicates().tolist(), format_func=label, key=key)


def available_download(ds, key):
    if not ds.files:
        return
    f = st.selectbox("Output file", ds.files, key=key + "_file")
    if st.button("Prepare download", key=key + "_prepare"):
        st.session_state[key + "_prepared"] = (ds.kind, ds.id, f, ds.bytes(f))
    prepared = st.session_state.get(key + "_prepared")
    if prepared and prepared[:3] == (ds.kind, ds.id, f):
        st.download_button(
            "Download " + f,
            prepared[3],
            file_name=f,
            mime="text/csv" if f.endswith(".csv") else "application/json",
            key=key + "_download",
        )


def render_policy_comparison(df, key, show_manual_toggle=True):
    """Unified KPI strip, cost/service charts, and cleanly formatted comparison table."""
    if df is None or df.empty:
        st.info("No policy comparison data available.")
        return False
    x = labeled(df)
    best = x.loc[x.objective.idxmin()]
    base = baseline_row(x)
    reduction = 100.0 * (base.objective - best.objective) / max(1.0, base.objective) if base is not None else 0.0
    base_lbl = label(base.method) if base is not None and "method" in base else "baseline"

    c1, c2, c3, c4 = st.columns(4)
    c1.metric(
        "Lowest modeled objective",
        money(best.objective),
        f"{reduction:.1f}% lower vs {base_lbl}" if base is not None and best.get("method") != base.get("method") else None,
        delta_color="normal",
    )
    fill_delta = (
        f"{100.0 * (best.fill_rate - base.fill_rate):+.1f} pp vs {base_lbl}"
        if base is not None and best.get("method") != base.get("method")
        else None
    )
    c2.metric("Fill rate", pct(best.fill_rate), fill_delta)
    if "direct_cost" in best and pd.notna(best.direct_cost):
        dc_delta = None
        if base is not None and "direct_cost" in base and pd.notna(base.direct_cost) and best.get("method") != base.get("method"):
            diff = float(best.direct_cost) - float(base.direct_cost)
            dc_delta = f"{'-' if diff < 0 else '+'}${abs(diff):,.0f} vs {base_lbl}"
        c3.metric("Direct operating cost", money(best.direct_cost), dc_delta, delta_color="inverse")
    else:
        c3.metric("Picking cost", money(best.get("picking_cost")))
    if "cost_per_fulfilled" in best and pd.notna(best.cost_per_fulfilled):
        c4.metric("Cost per fulfilled unit", money_unit(best.cost_per_fulfilled), f"{number(best.unmet)} unmet", delta_color="off")
    else:
        c4.metric("Unmet units", number(best.get("unmet")))

    st.caption(
        f"Best objective: **{best.policy}**. Direct operating cost reflects inbound, picking, outbound, and holding; "
        "shortage penalty is a modeled lost-sales weight, not a cash expense."
    )

    has_manual = "method" in x.columns and (x["method"] == "S01_manual").any() and len(x) > 2
    hide_manual = False
    if show_manual_toggle and has_manual:
        hide_manual = st.checkbox(
            "Hide S01 Manual baseline in charts (zoom in on S02–S06)",
            value=False,
            key=f"{key}_hide_manual",
        )
    chart_df = x[x["method"] != "S01_manual"].copy() if hide_manual else x

    left, right = st.columns([1.35, 1])
    with left:
        st.markdown("**Modeled cost breakdown**")
        sub_direct = [k for k in ("inbound_cost", "picking_cost", "outbound_cost", "holding_cost") if k in chart_df.columns]
        if sub_direct:
            components = sub_direct + (["shortage_cost"] if "shortage_cost" in chart_df.columns else [])
        elif {"direct_cost", "shortage_cost"} <= set(chart_df.columns):
            components = ["direct_cost", "shortage_cost"]
        else:
            components = []
        if components:
            long = chart_df.melt(id_vars=["policy"], value_vars=components, var_name="component", value_name="cost")
            long["component_label"] = long["component"].map(component_label)
            color_map = {component_label(k): COST[k] for k in components}
            fig = px.bar(
                long,
                x="policy",
                y="cost",
                color="component_label",
                color_discrete_map=color_map,
                labels={"policy": "", "cost": "Cost ($)", "component_label": ""},
            )
            graph(fig, f"{key}_cost", y_kind="money")
        else:
            fig = px.bar(
                chart_df,
                x="policy",
                y="objective",
                color="policy",
                color_discrete_sequence=PALETTE,
                labels={"policy": "", "objective": "Objective ($)"},
            )
            fig.update_layout(showlegend=False)
            graph(fig, f"{key}_objective", y_kind="money", multi_series=False)

    with right:
        st.markdown("**Demand fill rate**")
        fill_df = chart_df.assign(fill_pct=chart_df.fill_rate * 100.0)
        fig = px.bar(
            fill_df,
            x="policy",
            y="fill_pct",
            text=fill_df.fill_pct.map(lambda v: f"{v:.1f}%"),
            color="policy",
            color_discrete_sequence=PALETTE,
            labels={"policy": "", "fill_pct": "Fill rate (%)"},
        )
        min_fill = float(fill_df.fill_pct.min()) if not fill_df.fill_pct.dropna().empty else 0.0
        y_min = max(0.0, min_fill - 4.0) if hide_manual and min_fill > 50 else 0.0
        fig.update_yaxes(range=[y_min, 103])
        fig.update_traces(textposition="outside")
        fig.update_layout(showlegend=False)
        graph(fig, f"{key}_fill", y_kind="percent", multi_series=False)

    st.markdown("**Policy comparison**")
    table = prepare_comparison_table(df)
    display(table, column_config=comparison_column_config(table))
    return hide_manual


def render_sensitivity(sensitivity, key, hide_manual=False):
    """Automation throughput sensitivity charts (80/100/120%) and collapsible table."""
    if sensitivity is None or sensitivity.empty:
        return
    y = labeled(sensitivity).sort_values(["capacity_pct", "method"])
    if hide_manual and "method" in y.columns:
        y = y[y["method"] != "S01_manual"]
    st.caption("Only automated picking minutes vary (80%, 100%, 120%); storage, demand, inventory, costs, and receipts stay fixed.")
    left, right = st.columns(2)
    with left:
        fig = px.line(
            y,
            x="capacity_pct",
            y="objective",
            color="policy",
            markers=True,
            color_discrete_sequence=PALETTE,
            labels={"capacity_pct": "Auto capacity (%)", "objective": "Objective ($)"},
        )
        fig.update_xaxes(tickvals=sorted(y["capacity_pct"].dropna().unique()), ticksuffix="%")
        graph(fig, f"{key}_sens_cost", y_kind="money", unified_hover=True)
    with right:
        fig = px.line(
            y.assign(fill_pct=y.fill_rate * 100.0),
            x="capacity_pct",
            y="fill_pct",
            color="policy",
            markers=True,
            color_discrete_sequence=PALETTE,
            labels={"capacity_pct": "Auto capacity (%)", "fill_pct": "Fill rate (%)"},
        )
        fig.update_xaxes(tickvals=sorted(y["capacity_pct"].dropna().unique()), ticksuffix="%")
        graph(fig, f"{key}_sens_fill", y_kind="percent", unified_hover=True)
    with st.expander("Sensitivity table & CSV download"):
        table = prepare_comparison_table(sensitivity.sort_values(["capacity_pct", "method"]))
        display(table, column_config=comparison_column_config(table))
        st.download_button(
            "Download sensitivity CSV",
            sensitivity.to_csv(index=False),
            "strategy_sensitivity.csv",
            "text/csv",
            key=f"{key}_sens_download",
        )


def overview(ds):
    df = require(ds, "comparison.csv")
    if df is None:
        return
    weekly = ds.table("weekly.csv")
    sensitivity = ds.table("sensitivity.csv")

    if sensitivity is not None and not sensitivity.empty:
        tab_comp, tab_sens = st.tabs(["Policy comparison", "Automation throughput sensitivity"])
        with tab_comp:
            hide_manual = render_policy_comparison(df, "overview")
            _render_weekly(weekly, hide_manual)
        with tab_sens:
            has_manual = "method" in sensitivity.columns and (sensitivity["method"] == "S01_manual").any()
            hide_sens_manual = (
                st.checkbox(
                    "Hide S01 Manual baseline in sensitivity charts",
                    value=False,
                    key="overview_sens_hide_manual",
                )
                if has_manual
                else False
            )
            render_sensitivity(sensitivity, "overview", hide_manual=hide_sens_manual)
    else:
        hide_manual = render_policy_comparison(df, "overview")
        _render_weekly(weekly, hide_manual)

    with st.expander("Configuration and file downloads"):
        st.json(ds.config)
        available_download(ds, "overview")


def _render_weekly(weekly, hide_manual=False):
    if weekly is None or weekly.empty:
        return
    st.markdown("**Weekly realized performance**")
    w = labeled(weekly)
    if hide_manual and "method" in w.columns:
        w = w[w["method"] != "S01_manual"]
    left, right = st.columns(2)
    with left:
        fig = px.line(
            w,
            x="week",
            y="objective",
            color="policy",
            markers=True,
            color_discrete_sequence=PALETTE,
            labels={"objective": "Objective ($)", "week": "Week"},
        )
        graph(fig, "weekly-objective", y_kind="money", unified_hover=True)
    with right:
        fig = px.line(
            w.assign(fill_pct=w.fill_rate * 100.0),
            x="week",
            y="fill_pct",
            color="policy",
            markers=True,
            color_discrete_sequence=PALETTE,
            labels={"fill_pct": "Fill rate (%)", "week": "Week"},
        )
        graph(fig, "weekly-fill", y_kind="percent", unified_hover=True)


def network(ds):
    inv = require(ds, "inventory.csv")
    if inv is None:
        return
    f1, f2 = st.columns([2, 1])
    with f1:
        policy = select_policy(inv, "network_policy")
    with f2:
        weeks = sorted(inv.week.unique())
        week = st.selectbox("Week", weeks, key="network_week")
    view = inv[(inv.method == policy) & (inv.week == week) & (inv.dc != "UPSTREAM")].copy()

    c1, c2, c3 = st.columns(3)
    c1.metric("Units newly placed", number(view.placed.sum()))
    c2.metric("Units picked", number(view.picked.sum()))
    c3.metric("Ending DC inventory", number(view.ending.sum()))

    left, right = st.columns(2)
    with left:
        st.markdown("**Inventory placement by DC and area**")
        g = view.groupby(["dc", "area"], as_index=False).placed.sum()
        g["area_label"] = g["area"].str.capitalize()
        fig = px.bar(
            g,
            x="dc",
            y="placed",
            color="area_label",
            color_discrete_map={"Manual": AREA["manual"], "Auto": AREA["auto"]},
            labels={"dc": "DC", "placed": "Placed units", "area_label": ""},
        )
        graph(fig, "network-placements", y_kind="units")
    with right:
        st.markdown("**Regional fulfillment from each DC**")
        flow = ds.table("flows.csv")
        if flow is None or flow.empty:
            st.info("No flow records.")
        else:
            flow = flow[(flow.method == policy) & (flow.week == week)]
            if flow.empty:
                st.info("No fulfilled demand for this selection.")
            else:
                matrix = flow.pivot_table(index="dc", columns="region", values="picked", aggfunc="sum", fill_value=0)
                fig = px.imshow(
                    matrix,
                    aspect="auto",
                    text_auto=",.0f",
                    color_continuous_scale=["#edf3f5", "#147c86"],
                    labels={"color": "Picked units", "x": "Region", "y": "DC"},
                )
                fig.update_traces(hovertemplate="DC: %{y}<br>Region: %{x}<br>Picked: %{z:,.0f} units<extra></extra>")
                graph(fig, "network-flow")

    util = ds.table("utilization.csv")
    if util is not None and not util.empty:
        st.markdown("**Operational capacity utilization**")
        u = util[(util.method == policy) & (util.week == week)].copy()
        u["location"] = u.dc + " · " + u.area.str.capitalize()
        u["Storage"] = 100.0 * u.volume_used / u.volume_capacity.replace(0, np.nan)
        u["Picking"] = 100.0 * u.minutes_used / u.minute_capacity.replace(0, np.nan)
        g = u.melt(id_vars="location", value_vars=["Storage", "Picking"], var_name="resource", value_name="percent")
        fig = px.bar(
            g,
            x="location",
            y="percent",
            color="resource",
            barmode="group",
            color_discrete_sequence=["#157c86", "#355c9b"],
            labels={"location": "", "percent": "Utilization (%)", "resource": ""},
        )
        fig.add_hline(y=100, line_dash="dash", line_color="#be5f46")
        graph(fig, "utilization", y_kind="percent")

    sku_table = prepare_network_sku_table(view)
    active_count = int(((sku_table["placed"] > 0) | (sku_table["picked"] > 0) | (sku_table["ending"] > 0)).sum()) if not sku_table.empty else 0
    with st.expander(f"Inspect SKU-level allocation ({active_count:,} active / {len(sku_table):,} total rows)"):
        s1, s2 = st.columns([2, 1])
        query = s1.text_input("Filter by SKU or DC", value="", key="network_sku_search")
        active_only = s2.checkbox("Active rows only", value=True, key="network_active_only")
        shown = sku_table
        if active_only and not shown.empty:
            shown = shown[(shown["placed"] > 0) | (shown["picked"] > 0) | (shown["ending"] > 0)]
        if query.strip():
            q = query.strip().upper()
            shown = shown[shown["sku"].str.upper().str.contains(q) | shown["dc"].str.upper().str.contains(q)]
        display(shown.head(500), column_config=units_column_config(shown))
        if len(shown) > 500:
            st.caption(f"Showing top 500 of {len(shown):,} matching rows (sorted by placement & picks).")


def inventory(ds):
    inv = require(ds, "inventory.csv")
    if inv is None:
        return
    f1, f2 = st.columns(2)
    with f1:
        policy = select_policy(inv, "inventory_policy")
    with f2:
        sku = st.selectbox("SKU", ["All SKUs"] + sorted(inv.sku.unique()), key="inventory_sku")
    view = inv[inv.method == policy].copy()
    if sku != "All SKUs":
        view = view[view.sku == sku]

    balance_err = float((view.opening + view.arrivals + view.placed - view.picked - view.ending).abs().max()) if not view.empty else 0.0
    st.caption(f"Inventory conservation check: max balance residual `{balance_err:.2e}` units across {len(view):,} SKU-week records.")

    view["level"] = np.where(view.dc == "UPSTREAM", "Upstream", "Distribution centers")
    left, right = st.columns(2)
    with left:
        st.markdown("**Ending inventory by echelon**")
        g = view.groupby(["week", "level"], as_index=False).ending.sum()
        fig = px.line(
            g,
            x="week",
            y="ending",
            color="level",
            markers=True,
            color_discrete_sequence=PALETTE,
            labels={"ending": "Ending units", "week": "Week", "level": ""},
        )
        graph(fig, "inventory-ending", y_kind="units", unified_hover=True)
    with right:
        st.markdown("**Weekly stock movement**")
        dc = view[view.dc != "UPSTREAM"].groupby("week", as_index=False)[["placed", "picked"]].sum()
        receipt = view[view.dc == "UPSTREAM"].groupby("week", as_index=False).arrivals.sum()
        g = dc.merge(receipt, on="week", how="outer").fillna(0).melt(id_vars="week", var_name="movement", value_name="units")
        g["movement_label"] = g["movement"].map(lambda m: MOVEMENT_LABELS.get(m, m.capitalize()))
        fig = px.bar(
            g,
            x="week",
            y="units",
            color="movement_label",
            barmode="group",
            color_discrete_sequence=PALETTE,
            labels={"week": "Week", "units": "Units", "movement_label": ""},
        )
        graph(fig, "inventory-movement", y_kind="units")

    shortages = ds.table("shortages.csv")
    if shortages is not None and not shortages.empty:
        st.markdown("**Forecast vs. actual demand**")
        sh = shortages[shortages.method == policy]
        if sku != "All SKUs":
            sh = sh[sh.sku == sku]
        sh = sh.groupby("week", as_index=False)[["forecast", "actual", "unmet"]].sum()
        long = sh.melt(id_vars="week", var_name="measure", value_name="units")
        long["measure_label"] = long["measure"].map(lambda m: DEMAND_LABELS.get(m, m.capitalize()))
        fig = px.line(
            long,
            x="week",
            y="units",
            color="measure_label",
            markers=True,
            color_discrete_sequence=PALETTE,
            labels={"week": "Week", "units": "Units", "measure_label": ""},
        )
        graph(fig, "inventory-demand", y_kind="units", unified_hover=True)

    ledger = prepare_inventory_table(view)
    with st.expander(f"Inspect SKU-week inventory ledger ({len(ledger):,} rows) & downloads"):
        st.caption("Negative upstream placement represents stock leaving upstream; DC placement is positive.")
        display(ledger.head(500), column_config=units_column_config(ledger))
        if len(ledger) > 500:
            st.caption(f"Showing first 500 of {len(ledger):,} rows. Filter by SKU above or download the full CSV below.")
        available_download(ds, "inventory")


def diagnostics(ds):
    d = require(ds, "solver_diagnostics.csv")
    if d is None:
        return
    if not {"week", "stage", "method"} <= set(d):
        display(d)
        return
    stages = sorted(d.stage.unique())
    default_idx = stages.index("planning") if "planning" in stages else 0
    stage = st.radio("Solver stage", stages, index=default_idx, horizontal=True, key="stage", format_func=str.capitalize)
    x = d[d.stage == stage].copy()
    s = x[x.source == "solver"]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Solve records", f"{len(x):,}")
    c2.metric("Total solver time", seconds_fmt(x.seconds.sum()))
    c3.metric("Time-limit hits", f"{int(x.termination.astype(str).str.lower().str.contains('timelimit').sum()):,}")
    c4.metric("Mean solver gap", pct(s.gap.mean(), decimals=2) if s.gap.notna().any() else "—")

    x_labeled = labeled(x)
    left, right = st.columns(2)
    with left:
        st.markdown("**Runtime by week**")
        fig = px.bar(
            x_labeled,
            x="week",
            y="seconds",
            color="policy",
            barmode="group",
            color_discrete_sequence=PALETTE,
            labels={"week": "Week", "seconds": "Seconds"},
        )
        graph(fig, "diag-runtime", y_kind="seconds")
    with right:
        st.markdown("**Reported optimality gap**")
        g = x_labeled[x_labeled.gap.notna()].assign(gap_pct=lambda y: (y.gap * 100.0).where(y.gap.abs() >= 1e-6, 0.0))
        if not g.empty:
            fig = px.line(
                g,
                x="week",
                y="gap_pct",
                color="policy",
                markers=True,
                color_discrete_sequence=PALETTE,
                labels={"gap_pct": "Gap (%)", "week": "Week"},
            )
            if stage == "planning" and "mip_gap" in ds.config:
                fig.add_hline(y=100.0 * float(ds.config["mip_gap"]), line_dash="dash", line_color="#c28730")
            graph(fig, "diag-gap", y_kind="percent", unified_hover=True)
        else:
            st.info("No solver bound is available for these records.")

    st.caption("A positive gap reflects the incumbent relative to the best LP bound; heuristic-only weeks have no solver gap.")
    table = prepare_diagnostics_table(x)
    with st.expander(f"Per-week solver diagnostics ({len(table):,} rows) & downloads", expanded=len(table) <= 48):
        display(table, column_config=diagnostics_column_config(table))
        available_download(ds, "diagnostics")
