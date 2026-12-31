"""Streamlit decision-support application. All experiment data travels via HTTP."""
import json
import os
import time
import pandas as pd
import streamlit as st

from warehouse_dashboard.client import Client, Dataset, APIError, check_password, operator_enabled
from warehouse_dashboard.formatting import (
    format_dataset_caption,
    prepare_comparison_table,
    prepare_jobs_table,
    seconds_fmt,
)
from warehouse_dashboard import views, strategy_views

st.set_page_config(
    page_title="Inventory Network Optimizer",
    page_icon="📦",
    layout="wide",
    initial_sidebar_state="expanded",
)
st.markdown(
    """
<style>
.block-container {max-width: 1390px; padding-top: 1.4rem; padding-bottom: 2.5rem;}
[data-testid="stSidebar"] {background: #edf3f6;}
[data-testid="stMetric"] {background:white;border:1px solid #dce5ea;border-radius:10px;padding:14px 16px;}
[data-testid="stMetricLabel"] {font-size:.82rem;color:#536a79;}
[data-testid="stMetricValue"] {font-size:1.7rem;font-weight:650;letter-spacing:-.035em;}
[data-testid="stPlotlyChart"] {background:white;border:1px solid #dce5ea;border-radius:10px;padding:8px;}
h1,h2,h3 {letter-spacing:-.03em;}
</style>
""",
    unsafe_allow_html=True,
)

client = Client()
password = os.getenv("WAREHOUSE_DASHBOARD_PASSWORD", "")
enabled = not client.public and operator_enabled(password, client.key)
if not enabled:
    st.session_state["operator"] = False
operator = bool(st.session_state.get("operator", False)) and enabled


def login():
    global operator
    with st.sidebar:
        if client.public:
            st.caption("Public demo · synthetic benchmarks only")
        elif operator:
            st.success("Operator access")
            if st.button("Sign out", width="stretch"):
                # Clear private experiment downloads, selection and status on logout.
                st.session_state.clear()
                st.rerun()
        elif enabled:
            with st.expander("Operator sign in"):
                with st.form("login", clear_on_submit=True):
                    candidate = st.text_input("Dashboard password", type="password")
                    submit = st.form_submit_button("Sign in", width="stretch")
                if submit:
                    if check_password(candidate, password, client.key):
                        st.session_state["operator"] = True
                        st.rerun()
                    else:
                        time.sleep(0.5)
                        st.error("Invalid password.")
        else:
            st.caption("Live optimization is disabled. Configure operator access on the server.")


def scenario():
    st.subheader("Scenario configuration")
    st.caption("Define a synthetic network and compare greedy, one-week, and multi-week planning policies.")
    try:
        presets = [s for s in client.scenarios() if s["config"]["mode"] == "dynamic"]
    except APIError:
        presets = []
    if not presets:
        st.info("No scenario presets available. The backend must be running.")
        return
    preset = st.selectbox("Starting scenario", presets, format_func=lambda p: p["name"], key="scenario_preset")
    cfg = preset["config"]
    suffix = preset["id"]
    with st.form("scenario_" + suffix):
        name = st.text_input("Experiment name", value=preset["name"], max_chars=120)
        a, b, c = st.columns(3)
        n_skus = a.number_input("SKUs", min_value=1, max_value=100, value=cfg["n_skus"], step=1)
        n_dcs = b.number_input("Distribution centers", min_value=1, max_value=4, value=cfg["n_dcs"], step=1)
        n_regions = c.number_input("Demand regions", min_value=1, max_value=6, value=cfg["n_regions"], step=1)
        a, b, c = st.columns(3)
        weeks = a.number_input("Evaluation weeks", min_value=1, max_value=12, value=cfg["weeks"], step=1)
        horizon = b.number_input("Rolling horizon (weeks)", min_value=1, max_value=8, value=max(cfg["horizons"]), step=1)
        seed = c.number_input("Random seed", min_value=0, max_value=2**32 - 1001, value=cfg["seed"], step=1)
        st.markdown("**Solver and cost assumptions**")
        a, b, c = st.columns(3)
        seconds = a.number_input("Seconds per solve", min_value=0.1, max_value=120.0, value=float(cfg["time_limit"]), step=1.0)
        gap = b.number_input("Target MIP gap (%)", min_value=0.0, max_value=25.0, value=100 * cfg["mip_gap"], step=0.5)
        exclusive = c.checkbox("Exclusive area per SKU/DC", value=cfg["exclusive"])
        a, b = st.columns(2)
        zone = a.number_input("DC holding ($/unit/week)", min_value=0.0, max_value=100.0, value=float(cfg["zone_holding"]), step=0.01)
        upstream = b.number_input("Upstream holding ($/unit/week)", min_value=0.0, max_value=100.0, value=float(cfg["upstream_holding"]), step=0.01)
        submitted = st.form_submit_button("Submit optimization" if operator else "Preview configuration", type="primary")
    config = dict(
        mode="dynamic",
        n_skus=int(n_skus),
        n_dcs=int(n_dcs),
        n_regions=int(n_regions),
        weeks=int(weeks),
        seed=int(seed),
        horizons=sorted(set([1, int(horizon)])),
        time_limit=float(seconds),
        mip_gap=float(gap) / 100,
        exclusive=exclusive,
        zone_holding=float(zone),
        upstream_holding=float(upstream),
    )
    st.caption(
        f"Up to {int(n_skus * n_dcs * n_regions * 2 * horizon):,} pre-pruning fulfillment variables per planning window. "
        "One solver thread; actual runtime varies."
    )
    if client.public:
        st.info("Public demonstration: preview and download scenario configuration. Live optimization is not available here.")
    elif not operator:
        st.info("Read-only demonstration: configure or copy a scenario, but only an authenticated operator can submit it.")
    if submitted:
        if horizon > weeks or n_skus * n_dcs * n_regions * horizon > 12000:
            st.error("Use a horizon no longer than the evaluation period and reduce the model size.")
        elif not name.strip():
            st.error("Provide an experiment name.")
        elif operator:
            try:
                job = client.submit(name, config)
                st.session_state["last_job"] = job["id"]
                st.success(f"Job queued: {job['id'][:8]}. Open Experiment history to monitor it.")
            except APIError as e:
                st.error(str(e))
        else:
            st.success("Configuration preview ready. No optimization submitted.")
    with st.expander("Scenario JSON", expanded=False):
        st.json(config)
        st.download_button("Download configuration", json.dumps(config, indent=2), "scenario.json", "application/json")


def history():
    st.subheader("Experiment history")
    if not operator:
        st.info("Live experiments are visible to authorized operators only. Explore the public benchmarks in the analytical pages.")
        return
    st.caption("Queued and running jobs can be cancelled. Results appear only after successful publication.")
    # Explicit refresh avoids background polling by anonymous visitors.
    st.button("Refresh jobs", key="refresh_jobs")
    jobs = client.jobs()
    if not jobs:
        st.info("No experiments submitted yet.")
        return
    jobs_df = prepare_jobs_table(jobs)
    views.display(
        jobs_df,
        column_config={
            "job_id": st.column_config.TextColumn("Job ID"),
            "name": st.column_config.TextColumn("Experiment"),
            "status": st.column_config.TextColumn("Status"),
            "created": st.column_config.TextColumn("Created (UTC)"),
            "runtime_seconds": st.column_config.NumberColumn("Runtime", format="%.1f s"),
        },
    )
    ids = [j["id"] for j in jobs]
    names = {j["id"]: j["name"] for j in jobs}
    preferred = st.session_state.get("last_job")
    job_id = st.selectbox(
        "Inspect experiment",
        ids,
        index=ids.index(preferred) if preferred in ids else 0,
        format_func=lambda i: f"{names[i]} · {i[:8]}",
        key="inspect_job",
    )
    job = client.job(job_id)
    a, b, c = st.columns(3)
    a.metric("Status", job["status"].capitalize())
    b.metric("Runtime", seconds_fmt(job.get("runtime_seconds")))
    c.metric("Cancellation requested", "Yes" if job.get("cancel_requested") else "No")
    if job.get("error"):
        st.error(job["error"])
    if job["status"] in ("queued", "running") and not job.get("cancel_requested"):
        if st.button("Request cancellation"):
            client.cancel(job_id)
            st.rerun()
    if job["status"] == "completed":
        ds = Dataset(client, "job", job_id, job["name"], job["config"], tuple(client.files(job_id)))
        views.overview(ds)
    with st.expander("Job events"):
        views.display(pd.DataFrame(client.events(job_id)))
    completed = [j for j in jobs if j["status"] == "completed"]
    if len(completed) >= 2:
        with st.expander("Compare two completed experiments"):
            ids2 = [j["id"] for j in completed]
            pair = st.multiselect("Experiments", ids2, max_selections=2, format_func=lambda i: f"{names[i]} · {i[:8]}")
            if len(pair) == 2:
                frames = []
                configs = []
                for id2 in pair:
                    j = next(j for j in completed if j["id"] == id2)
                    configs.append(j["config"])
                    ds = Dataset(client, "job", id2, j["name"], j["config"], tuple(client.files(id2)))
                    df = ds.table("comparison.csv")
                    if df is not None:
                        frames.append(df.assign(experiment=f"{j['name']} · {id2[:8]}"))
                if configs[0] != configs[1]:
                    st.warning("Configurations differ. Compare only matched demand, capacity, and objective assumptions.")
                if frames:
                    table = prepare_comparison_table(pd.concat(frames, ignore_index=True))
                    cols = [c for c in ("experiment", "policy", "objective", "direct_cost", "fill_rate_pct", "unmet") if c in table]
                    views.display(table[cols], column_config=views.comparison_column_config(table[cols]))
                    st.json(configs)


with st.sidebar:
    st.markdown("## Inventory Network\nOptimizer")
    st.caption("V0.7 · Decision support")
    pages = ["Overview", "Network allocation", "Inventory dynamics", "Solver diagnostics", "Scenario configuration"]
    if client.public and os.getenv("WAREHOUSE_GUEST_API_URL"):
        pages.append("Guest experiments")
    if not client.public:
        pages.append("Experiment history")
    page = st.radio("Navigate", pages, label_visibility="collapsed")
    st.divider()
login()

try:
    if page == "Scenario configuration":
        scenario()
    elif page == "Experiment history":
        history()
    elif page == "Guest experiments":
        if strategy_views.guest_available():
            strategy_views.guest_page()
        else:
            st.info("Guest execution is disabled. Explore the precomputed benchmarks on Overview.")
    else:
        refs = client.references()
        with st.sidebar:
            st.markdown("**Experiment data**")
            kind = st.radio(
                "Data source",
                ["Reference benchmark", "Live completed job"] if operator else ["Reference benchmark"],
                key="source",
            )
            if kind == "Reference benchmark":
                if not refs:
                    st.error("Reference data unavailable.")
                    st.stop()
                chosen = st.selectbox("Benchmark", refs, format_func=lambda j: j["name"])
                ds = Dataset(client, "reference", chosen["id"], chosen["name"], chosen["config"], tuple(chosen["files"]))
            else:
                completed = [j for j in client.jobs() if j["status"] == "completed"]
                if not completed:
                    st.info("No completed jobs. Submit a scenario first.")
                    st.stop()
                chosen = st.selectbox("Experiment", completed, format_func=lambda j: f"{j['name']} · {j['id'][:8]}")
                ds = Dataset(client, "job", chosen["id"], chosen["name"], chosen["config"], tuple(client.files(chosen["id"])))
            if st.button("Refresh data", width="stretch", key="refresh_data"):
                st.rerun()

        st.markdown(f"## {ds.name}")
        st.caption(format_dataset_caption(ds.config, ds.kind))
        {
            "Overview": views.overview,
            "Network allocation": views.network,
            "Inventory dynamics": views.inventory,
            "Solver diagnostics": views.diagnostics,
        }[page](ds)
except APIError as e:
    st.error(str(e))
    st.button("Retry", key="retry_backend")
