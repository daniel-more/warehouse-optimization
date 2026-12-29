"""Chart and table rendering for synthetic reference runs and completed API jobs."""
import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

COLORS = {"greedy": "#8092a3", "myopic": "#157c86", "rolling_4": "#355c9b"}
PALETTE = ["#157c86", "#355c9b", "#d39a42", "#7895ad", "#8c65a8", "#688a68"]
AREA = {"manual": "#d39a42", "auto": "#157c86", "automated": "#157c86"}
COST = {
    "inbound_cost": "#7895ad",
    "picking_cost": "#157c86",
    "outbound_cost": "#355c9b",
    "holding_cost": "#8c65a8",
    "shortage_cost": "#d39a42"
}


def money(v):
    return f"${v:,.0f}"


def number(v):
    return f"{v:,.1f}".rstrip("0").rstrip(".") if pd.notna(v) else "—"


def label(method):
    return {
        "greedy": "Greedy",
        "myopic": "Myopic (H=1)"
    }.get(
        method,
        method.replace("rolling_", "Rolling H=").replace(
            "_", " ").capitalize() if not method.startswith("rolling_") else
        method.replace("rolling_", "Rolling H="))


def labeled(df):
    x = df.copy()
    if "method" in x: x["policy"] = x.method.map(label)
    return x


def graph(fig, key):
    fig.update_layout(template="plotly_white",
                      height=330,
                      margin=dict(l=20, r=20, t=35, b=30),
                      font=dict(color="#24394a", size=12),
                      legend=dict(orientation="h", y=-.20, title_text=""),
                      paper_bgcolor="#ffffff",
                      plot_bgcolor="#ffffff")
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(gridcolor="#e8edf2", zeroline=False)
    st.plotly_chart(fig,
                    width="stretch",
                    key=key,
                    config={"displaylogo": False})


def display(df, **kwargs):
    st.dataframe(df, hide_index=True, width="stretch", **kwargs)


def require(ds, filename):
    df = ds.table(filename)
    if df is None or df.empty:
        st.info(
            "This output is not available for the selected experiment. Select a completed dynamic scenario for this view."
        )
        return None
    return df


def select_policy(df, key):
    return st.selectbox("Policy",
                        df.method.drop_duplicates().tolist(),
                        format_func=label,
                        key=key)


def available_download(ds, key):
    if not ds.files: return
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
            key=key + "_download")


def overview(ds):
    st.subheader("Policy performance")
    df = require(ds, "comparison.csv")
    if df is None: return
    df = labeled(df)
    best = df.loc[df.objective.idxmin()]
    baseline = df[df.method == "greedy"]
    b = baseline.iloc[0] if not baseline.empty else df.iloc[0]
    reduction = 100 * (b.objective -
                       best.objective) / b.objective if b.objective else 0
    a, c, d, e = st.columns(4)
    a.metric("Lowest modeled objective",
             money(best.objective),
             f"{reduction:.1f}% lower vs {label(b.method)}",
             delta_color="normal")
    c.metric("Fill rate of lowest-cost policy", f"{best.fill_rate:.2%}",
             f"{100*(best.fill_rate-b.fill_rate):+.2f} pp")
    if "direct_cost" in best:
        d.metric("Direct operating cost", money(best.direct_cost))
    else:
        d.metric("Picking cost", money(best.picking_cost))
    e.metric("Unmet units", number(best.unmet))
    st.caption(
        f"Selected best objective: {label(best.method)}. Reported costs are synthetic modeled amounts, not actual financial savings."
    )
    left, right = st.columns([1.4, 1])
    with left:
        st.markdown("**Modeled cost components**")
        components = [k for k in COST if k in df.columns]
        if components:
            long = df.melt(id_vars=["policy"],
                           value_vars=components,
                           var_name="component",
                           value_name="cost")
            long["component"] = long.component.str.replace(
                "_cost", "").str.capitalize()
            graph(
                px.bar(long,
                       x="policy",
                       y="cost",
                       color="component",
                       color_discrete_sequence=[COST[k] for k in components],
                       labels={
                           "policy": "",
                           "cost": "Cost ($)"
                       }), "cost")
        else:
            graph(
                px.bar(df,
                       x="policy",
                       y="objective",
                       color="policy",
                       color_discrete_sequence=PALETTE,
                       labels={
                           "policy": "",
                           "objective": "Objective ($)"
                       }), "objective")
    with right:
        st.markdown("**Demand fulfillment**")
        chart = df.assign(fill_pct=df.fill_rate * 100)
        fig = px.bar(chart,
                     x="policy",
                     y="fill_pct",
                     text=chart.fill_pct.map(lambda x: f"{x:.1f}%"),
                     color="policy",
                     color_discrete_sequence=PALETTE,
                     labels={
                         "policy": "",
                         "fill_pct": "Fill rate (%)"
                     })
        fig.update_yaxes(range=[0, 105])
        fig.update_layout(showlegend=False)
        graph(fig, "fill")
    st.markdown("**Policy comparison**")
    cols = [
        k for k in [
            "policy", "objective", "direct_cost", "shortage_cost", "fill_rate",
            "unmet", "fulfilled"
        ] if k in df
    ]
    display(df[cols],
            column_config={
                "objective":
                st.column_config.NumberColumn("Objective ($)",
                                              format="dollar"),
                "direct_cost":
                st.column_config.NumberColumn("Direct cost ($)",
                                              format="dollar"),
                "shortage_cost":
                st.column_config.NumberColumn("Shortage penalty ($)",
                                              format="dollar"),
                "fill_rate":
                st.column_config.NumberColumn("Fill rate", format="percent")
            })
    weekly = ds.table("weekly.csv")
    if weekly is not None and not weekly.empty:
        st.markdown("**Weekly realized performance**")
        l, r = st.columns(2)
        w = labeled(weekly)
        with l:
            graph(
                px.line(w,
                        x="week",
                        y="objective",
                        color="policy",
                        markers=True,
                        color_discrete_sequence=PALETTE,
                        labels={
                            "objective": "Objective ($)",
                            "week": "Week"
                        }), "weekly-objective")
        with r:
            graph(
                px.line(w.assign(fill_pct=w.fill_rate * 100),
                        x="week",
                        y="fill_pct",
                        color="policy",
                        markers=True,
                        color_discrete_sequence=PALETTE,
                        labels={
                            "fill_pct": "Fill rate (%)",
                            "week": "Week"
                        }), "weekly-fill")
    with st.expander("Configuration and downloads"):
        st.json(ds.config)
        available_download(ds, "overview")


def network(ds):
    st.subheader("Network allocation")
    inv = require(ds, "inventory.csv")
    if inv is None: return
    policy = select_policy(inv, "network_policy")
    weeks = sorted(inv.week.unique())
    week = st.selectbox("Week", weeks, key="network_week")
    view = inv[(inv.method == policy) & (inv.week == week) &
               (inv.dc != "UPSTREAM")].copy()
    x, y, z = st.columns(3)
    x.metric("Units newly placed", number(view.placed.sum()))
    y.metric("Units picked", number(view.picked.sum()))
    z.metric("Ending DC inventory", number(view.ending.sum()))
    l, r = st.columns(2)
    with l:
        st.markdown("**Inventory placement by DC and area**")
        g = view.groupby(["dc", "area"], as_index=False).placed.sum()
        graph(
            px.bar(g,
                   x="dc",
                   y="placed",
                   color="area",
                   color_discrete_map=AREA,
                   labels={
                       "dc": "DC",
                       "placed": "Placed units"
                   }), "network-placements")
    with r:
        st.markdown("**Regional fulfillment from each DC**")
        flow = ds.table("flows.csv")
        if flow is None or flow.empty: st.info("No flow records.")
        else:
            flow = flow[(flow.method == policy) & (flow.week == week)]
            if flow.empty: st.info("No fulfilled demand for this selection.")
            else:
                matrix = flow.pivot_table(index="dc",
                                          columns="region",
                                          values="picked",
                                          aggfunc="sum",
                                          fill_value=0)
                graph(
                    px.imshow(matrix,
                              aspect="auto",
                              text_auto=".0f",
                              color_continuous_scale=["#edf3f5", "#147c86"],
                              labels={
                                  "color": "Picked units",
                                  "x": "Region",
                                  "y": "DC"
                              }), "network-flow")
    util = ds.table("utilization.csv")
    if util is not None and not util.empty:
        st.markdown("**Operational capacity utilization**")
        u = util[(util.method == policy) & (util.week == week)].copy()
        u["location"] = u.dc + " / " + u.area
        u["Storage"] = 100 * u.volume_used / u.volume_capacity.replace(
            0, np.nan)
        u["Picking"] = 100 * u.minutes_used / u.minute_capacity.replace(
            0, np.nan)
        g = u.melt(id_vars="location",
                   value_vars=["Storage", "Picking"],
                   var_name="resource",
                   value_name="percent")
        fig = px.bar(g,
                     x="location",
                     y="percent",
                     color="resource",
                     barmode="group",
                     color_discrete_sequence=["#157c86", "#355c9b"],
                     labels={
                         "location": "",
                         "percent": "Utilization (%)"
                     })
        fig.add_hline(y=100, line_dash="dash", line_color="#be5f46")
        graph(fig, "utilization")
    st.markdown("**SKU-level allocation**")
    display(
        view[["sku", "dc", "area", "opening", "placed", "picked", "ending"]])


def inventory(ds):
    st.subheader("Inventory dynamics")
    inv = require(ds, "inventory.csv")
    if inv is None: return
    l, r = st.columns(2)
    with l:
        policy = select_policy(inv, "inventory_policy")
    with r:
        sku = st.selectbox("SKU", ["All SKUs"] + sorted(inv.sku.unique()),
                           key="inventory_sku")
    view = inv[inv.method == policy].copy()
    if sku != "All SKUs": view = view[view.sku == sku]
    view["level"] = np.where(view.dc == "UPSTREAM", "Upstream",
                             "Distribution centers")
    g = view.groupby(["week", "level"], as_index=False).ending.sum()
    graph(
        px.line(g,
                x="week",
                y="ending",
                color="level",
                markers=True,
                color_discrete_sequence=PALETTE,
                labels={
                    "ending": "Ending units",
                    "week": "Week"
                }), "inventory-ending")
    dc = view[view.dc != "UPSTREAM"].groupby(
        "week", as_index=False)[["placed", "picked"]].sum()
    receipt = view[view.dc == "UPSTREAM"].groupby(
        "week", as_index=False).arrivals.sum()
    g = dc.merge(receipt, on="week",
                 how="outer").fillna(0).melt(id_vars="week",
                                             var_name="movement",
                                             value_name="units")
    graph(
        px.bar(g,
               x="week",
               y="units",
               color="movement",
               barmode="group",
               color_discrete_sequence=PALETTE,
               labels={"week": "Week"}), "inventory-movement")
    view[
        "balance_error"] = view.opening + view.arrivals + view.placed - view.picked - view.ending
    st.caption(
        "Negative upstream placement represents stock leaving upstream; DC placement is positive. Fractional picks are intentional continuous planning quantities in V0.3."
    )
    st.metric("Maximum inventory balance residual",
              f"{view.balance_error.abs().max():.2e} units")
    display(view.drop(columns="level"))
    shortages = ds.table("shortages.csv")
    if shortages is not None and not shortages.empty:
        st.markdown("**Forecast vs. actual demand**")
        sh = shortages[shortages.method == policy]
        if sku != "All SKUs": sh = sh[sh.sku == sku]
        sh = sh.groupby("week",
                        as_index=False)[["forecast", "actual", "unmet"]].sum()
        graph(
            px.line(sh.melt(id_vars="week",
                            var_name="measure",
                            value_name="units"),
                    x="week",
                    y="units",
                    color="measure",
                    markers=True,
                    color_discrete_sequence=PALETTE), "inventory-demand")
    with st.expander("Download inventory outputs"):
        available_download(ds, "inventory")


def diagnostics(ds):
    st.subheader("Solver diagnostics")
    d = require(ds, "solver_diagnostics.csv")
    if d is None: return
    if not {"week", "stage", "method"} <= set(d):
        display(d)
        return
    stage = st.radio("Solver stage",
                     sorted(d.stage.unique()),
                     horizontal=True,
                     key="stage")
    x = d[d.stage == stage].copy()
    s = x[x.source == "solver"]
    a, b, c, dcol = st.columns(4)
    a.metric("Solve records", len(x))
    b.metric("Recorded solver seconds", f"{x.seconds.sum():.2f}")
    c.metric("Time-limit terminations",
             int(x.termination.str.lower().str.contains("timelimit").sum()))
    dcol.metric("Mean solver gap",
                f"{s.gap.mean():.2%}" if s.gap.notna().any() else "—")
    x = labeled(x)
    left, right = st.columns(2)
    with left:
        graph(
            px.bar(x,
                   x="week",
                   y="seconds",
                   color="policy",
                   barmode="group",
                   color_discrete_sequence=PALETTE,
                   labels={
                       "week": "Week",
                       "seconds": "Seconds"
                   }), "diag-runtime")
    with right:
        g = x[x.gap.notna()].assign(gap_pct=lambda y: y.gap * 100)
        if not g.empty:
            fig = px.line(g,
                          x="week",
                          y="gap_pct",
                          color="policy",
                          markers=True,
                          color_discrete_sequence=PALETTE,
                          labels={
                              "gap_pct": "Gap (%)",
                              "week": "Week"
                          })
            if stage == "planning" and "mip_gap" in ds.config:
                fig.add_hline(y=100 * ds.config["mip_gap"],
                              line_dash="dash",
                              line_color="#c28730")
            graph(fig, "diag-gap")
        else:
            st.info("No solver bound is available for these records.")
    st.caption(
        "A positive gap indicates a feasible incumbent relative to a bound, not a proven zero-gap optimum. Greedy-only rows have no solver gap."
    )
    display(x)
    with st.expander("Download diagnostics"):
        available_download(ds, "diagnostics")
