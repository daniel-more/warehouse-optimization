"""Business comparison wrapper and guest-only execution with immediate full visualization."""
import os
import pandas as pd
import requests
import streamlit as st

from .client import MemoryDataset
from . import views


def comparison(df, key, sensitivity=None):
    """Render matched policy comparison and optional automation sensitivity."""
    if df is None or df.empty:
        st.info("Strategy benchmark unavailable.")
        return
    hide_manual = views.render_policy_comparison(df, key)
    if sensitivity is not None and not sensitivity.empty:
        st.subheader("Automation throughput sensitivity")
        views.render_sensitivity(sensitivity, key, hide_manual=hide_manual)


def guest_request(path, method="GET", payload=None, token=None):
    base = os.getenv("WAREHOUSE_GUEST_API_URL", "").rstrip("/")
    if not base:
        raise RuntimeError("Guest execution is not configured.")
    try:
        r = requests.request(
            method,
            base + path,
            json=payload,
            headers={"Authorization": "Bearer " + token} if token else {},
            timeout=(3, 8),
            allow_redirects=False,
        )
        if not r.ok:
            raise RuntimeError(
                r.json().get("detail", "Request rejected") if r.status_code < 500 else "Guest service unavailable."
            )
        return r.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError("Guest service unavailable. Try the reference benchmark.")


def guest_available():
    if not os.getenv("WAREHOUSE_GUEST_API_URL"):
        return False
    try:
        return guest_request("/health").get("enabled", False)
    except RuntimeError:
        return False


def build_guest_dataset(job):
    """Adapt a completed guest result payload into a full MemoryDataset for all views."""
    data = job.get("result") or {}
    tables = {}
    for key in ("comparison", "weekly", "inventory", "flows", "utilization", "shortages", "solver_diagnostics"):
        rows = data.get(key)
        if rows:
            tables[f"{key}.csv"] = pd.DataFrame(rows)
    cfg = data.get("config") or {
        "mode": "strategy_study",
        "n_skus": 6,
        "n_dcs": 3,
        "n_regions": 5,
        "weeks": 4,
        "capacities": [job.get("capacity_pct", 100)],
        "time_limit": 1.0,
    }
    pct = job.get("capacity_pct", 100)
    return MemoryDataset(
        id=f"guest-{pct}",
        name=f"Guest experiment · {pct}% automated throughput",
        config=cfg,
        tables=tables,
    )


def _poll_guest_running(token, pct):
    """Poll guest job status every 2s until complete, then trigger full-app rerun."""
    @st.fragment(run_every="2s")
    def _monitor():
        try:
            current = guest_request("/status", token=token)["job"]
        except RuntimeError as ex:
            st.error(str(ex))
            return
        if not current or current["status"] != "running":
            st.rerun(scope="app")
            return
        st.info(f"Running six strategies at {pct}% automated throughput (auto-refreshing every 2s, up to 150s)...")
        if st.button("Refresh experiment"):
            st.rerun(scope="app")

    _monitor()


def guest_page():
    st.subheader("Invited guest experiments")
    st.caption("Six policies · 6 SKUs · 3 DCs · 5 regions · 4 weeks · fixed seed 42")
    token = st.session_state.get("guest_token")
    if not token:
        with st.form("guest_login", clear_on_submit=True):
            password = st.text_input("Guest password", type="password", max_chars=256)
            if st.form_submit_button("Guest sign in"):
                try:
                    st.session_state["guest_token"] = guest_request("/login", "POST", {"password": password})["token"]
                    st.rerun()
                except RuntimeError as ex:
                    st.error(str(ex))
        st.info("Public reference benchmarks remain available without a password.")
        return
    if st.button("Guest sign out"):
        try:
            guest_request("/logout", "POST", token=token)
        except RuntimeError:
            pass
        st.session_state.pop("guest_token", None)
        st.rerun()
    try:
        job = guest_request("/status", token=token)["job"]
    except RuntimeError as ex:
        st.session_state.pop("guest_token", None)
        st.error(str(ex))
        st.button("Return to sign in")
        return
    pct = st.radio("Automated picking throughput", [80, 100, 120], format_func=lambda x: f"{x}%", horizontal=True)
    if st.button("Run six strategies", disabled=bool(job and job["status"] == "running"), type="primary"):
        try:
            guest_request("/run", "POST", {"capacity_pct": pct}, token)
            st.rerun()
        except RuntimeError as ex:
            st.error(str(ex))
    if job:
        st.write(f"Experiment: {job['capacity_pct']}% automated throughput · {job['status'].capitalize()}")
        if job["status"] == "running":
            _poll_guest_running(token, job["capacity_pct"])
        elif job["status"] == "completed":
            ds = build_guest_dataset(job)
            has_detail = ds.table("inventory.csv") is not None and ds.table("solver_diagnostics.csv") is not None
            if has_detail:
                tab_ov, tab_net, tab_inv, tab_diag = st.tabs([
                    "Overview",
                    "Network & capacity",
                    "Inventory & demand",
                    "Solver diagnostics",
                ])
                with tab_ov:
                    views.overview(ds)
                with tab_net:
                    views.network(ds)
                with tab_inv:
                    views.inventory(ds)
                with tab_diag:
                    views.diagnostics(ds)
            else:
                df = ds.table("comparison.csv")
                comparison(df, "guest")
                if df is not None:
                    st.download_button(
                        "Download experiment results",
                        df.to_csv(index=False),
                        "guest_comparison.csv",
                        "text/csv",
                    )
        else:
            st.error(job.get("error", "Experiment failed."))
