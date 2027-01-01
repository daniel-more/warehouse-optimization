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
    n_skus = int(job.get("n_skus", 6))
    weeks = int(job.get("weeks", 4))
    seed = int(job.get("seed", 42))
    pct = int(job.get("capacity_pct", 100))
    cfg = data.get("config") or {
        "mode": "strategy_study",
        "n_skus": n_skus,
        "n_dcs": 3,
        "n_regions": 5,
        "weeks": weeks,
        "seed": seed,
        "capacities": [pct],
        "time_limit": 2.0,
        "relax_future": True,
    }
    return MemoryDataset(
        id=f"guest-{n_skus}sku-{weeks}w-s{seed}",
        name=f"Guest experiment · {n_skus} SKUs · {weeks} weeks · seed {seed}",
        config=cfg,
        tables=tables,
    )


def _format_account_summary(account):
    if not account:
        return None
    parts = [f"**{account.get('label', 'Guest demo')}**"]
    max_runs = account.get("max_runs")
    remaining = account.get("runs_remaining")
    if max_runs is not None and remaining is not None:
        parts.append(f"{remaining} / {max_runs} runs remaining")
    expires_at = account.get("expires_at")
    if expires_at:
        parts.append(f"expires {expires_at[:10]}")
    return " · ".join(parts)


def _poll_guest_running(token, job):
    """Poll guest job status every 2s until complete, then trigger full-app rerun."""
    n_skus = job.get("n_skus", 6)
    weeks = job.get("weeks", 4)
    seed = job.get("seed", 42)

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
        st.info(
            f"Running six strategies ({n_skus} SKUs · {weeks} weeks · seed {seed} · "
            "100% automated throughput, auto-refreshing every 2s)..."
        )
        if st.button("Refresh experiment"):
            st.rerun(scope="app")

    _monitor()


def guest_page():
    st.subheader("Invited guest experiments")
    st.caption("Six placement policies · 2–10 SKUs · 2–4 weeks · 3 DCs · 5 regions · 100% automated throughput")
    token = st.session_state.get("guest_token")
    if not token:
        with st.form("guest_login", clear_on_submit=True):
            code = st.text_input("Invite code", type="password", max_chars=256)
            if st.form_submit_button("Guest sign in"):
                try:
                    auth = guest_request("/login", "POST", {"code": code})
                    st.session_state["guest_token"] = auth["token"]
                    st.rerun()
                except RuntimeError as ex:
                    st.error(str(ex))
        st.info("Public reference benchmarks remain available without an invite code.")
        return

    try:
        state = guest_request("/status", token=token)
        job = state["job"]
        account = state.get("account")
    except RuntimeError as ex:
        st.session_state.pop("guest_token", None)
        st.error(str(ex))
        st.button("Return to sign in")
        return

    hdr_left, hdr_right = st.columns([3, 1])
    with hdr_left:
        summary = _format_account_summary(account)
        if summary:
            st.success(f"Signed in: {summary}")
    with hdr_right:
        if st.button("Guest sign out", width="stretch"):
            try:
                guest_request("/logout", "POST", token=token)
            except RuntimeError:
                pass
            st.session_state.pop("guest_token", None)
            st.rerun()

    c1, c2, c3 = st.columns(3)
    with c1:
        n_skus = st.slider("SKUs", min_value=2, max_value=10, value=6, step=1, key="guest_n_skus")
    with c2:
        weeks = st.slider("Weeks", min_value=2, max_value=4, value=4, step=1, key="guest_weeks")
    with c3:
        seed = st.number_input(
            "Random seed",
            min_value=0,
            max_value=2**32 - 1001,
            value=42,
            step=1,
            key="guest_seed",
        )
    st.caption("Fixed assumptions: 3 DCs · 5 regions · 100% automated picking throughput · 6 matched policies (S01–S06).")

    quota_exhausted = bool(account and account.get("max_runs") is not None and (account.get("runs_remaining") or 0) <= 0)
    is_running = bool(job and job["status"] == "running")
    if quota_exhausted and not is_running:
        st.warning("Run quota reached for this invite code. Your most recent experiment remains viewable below.")

    if st.button("Run six strategies", disabled=is_running or quota_exhausted, type="primary"):
        try:
            guest_request(
                "/run",
                "POST",
                {
                    "n_skus": int(n_skus),
                    "weeks": int(weeks),
                    "seed": int(seed),
                    "capacity_pct": 100,
                },
                token,
            )
            st.rerun()
        except RuntimeError as ex:
            st.error(str(ex))

    if job:
        j_skus = job.get("n_skus", 6)
        j_weeks = job.get("weeks", 4)
        j_seed = job.get("seed", 42)
        st.write(
            f"Experiment: {j_skus} SKUs · {j_weeks} weeks · seed {j_seed} · "
            f"100% automated throughput · {job['status'].capitalize()}"
        )
        if job["status"] == "running":
            _poll_guest_running(token, job)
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
