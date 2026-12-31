"""Business comparison wrapper and guest-only execution. No private API credentials."""
import os
import pandas as pd
import requests
import streamlit as st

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
            st.info("Optimization is running. Allow up to 150 seconds.")
            st.button("Refresh experiment")
        elif job["status"] == "completed":
            data = job["result"]
            df = pd.DataFrame(data["comparison"])
            comparison(df, "guest")
            st.download_button("Download experiment results", df.to_csv(index=False), "guest_comparison.csv", "text/csv")
        else:
            st.error(job.get("error", "Experiment failed."))
