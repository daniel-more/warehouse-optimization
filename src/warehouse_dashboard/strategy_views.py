"""Business comparison and guest-only execution. No private API credentials."""
import os,time
import pandas as pd
import plotly.express as px
import requests
import streamlit as st
from . import views

def comparison(df, key, sensitivity=None):
    if df is None or df.empty:
        st.info("Strategy benchmark unavailable.");return
    x=views.labeled(df)
    best=x.loc[x.objective.idxmin()];base=x[x.method=="S02_greedy"].iloc[0]
    a,b,c=st.columns(3)
    a.metric("Lowest modeled objective",views.money(best.objective),f"{100*(base.objective-best.objective)/max(1,base.objective):.1f}% lower vs greedy")
    b.metric("Fill rate",f"{best.fill_rate:.1%}");c.metric("Direct operating cost",views.money(best.direct_cost))
    st.caption(f"Lowest objective: {best.policy}. Synthetic costs, not actual savings. Shortage penalty is not a cash expense.")
    left,right=st.columns(2)
    with left:
        long=x.melt(id_vars=["policy"],value_vars=["direct_cost","shortage_cost"],var_name="component",value_name="cost")
        views.graph(px.bar(long,x="policy",y="cost",color="component",labels={"policy":"","cost":"Modeled cost ($)"}),key+"_cost")
    with right:
        views.graph(px.bar(x.assign(fill_pct=x.fill_rate*100),x="policy",y="fill_pct",labels={"policy":"","fill_pct":"Fill rate (%)"}),key+"_fill")
    cols=["policy","objective","direct_cost","shortage_cost","fill_rate","unmet","cost_per_fulfilled","auto_utilization","planning_seconds","mean_planning_gap","heuristic_weeks"]
    views.display(x[[k for k in cols if k in x]],column_config={"fill_rate":st.column_config.NumberColumn("Fill rate",format="percent"),
        "auto_utilization":st.column_config.NumberColumn("Auto throughput utilization",format="percent"),
        "mean_planning_gap":st.column_config.NumberColumn("Mean reported gap",format="percent")})
    st.caption("Solver gaps are conditional on available bounds; heuristic weeks include baseline weeks. Time limits may affect policy rankings.")
    if sensitivity is not None and not sensitivity.empty:
        st.subheader("Automation throughput sensitivity")
        y=views.labeled(sensitivity).sort_values("capacity_pct")
        st.caption("Only automated picking minutes change. All other scenario inputs remain fixed.")
        a,b=st.columns(2)
        with a:views.graph(px.line(y,x="capacity_pct",y="objective",color="policy",markers=True,labels={"capacity_pct":"Auto capacity (%)","objective":"Objective ($)"}),key+"_sens_cost")
        with b:views.graph(px.line(y.assign(fill_pct=y.fill_rate*100),x="capacity_pct",y="fill_pct",color="policy",markers=True,labels={"capacity_pct":"Auto capacity (%)","fill_pct":"Fill rate (%)"}),key+"_sens_fill")
        st.download_button("Download sensitivity results",sensitivity.to_csv(index=False),"strategy_sensitivity.csv","text/csv",key=key+"_download")

def guest_request(path,method="GET",payload=None,token=None):
    base=os.getenv("WAREHOUSE_GUEST_API_URL","").rstrip("/")
    if not base:raise RuntimeError("Guest execution is not configured.")
    try:
        r=requests.request(method,base+path,json=payload,headers={"Authorization":"Bearer "+token} if token else {},
                           timeout=(3,8),allow_redirects=False)
        if not r.ok:raise RuntimeError(r.json().get("detail","Request rejected") if r.status_code<500 else "Guest service unavailable.")
        return r.json()
    except (requests.RequestException,ValueError):raise RuntimeError("Guest service unavailable. Try the reference benchmark.")

def guest_available():
    if not os.getenv("WAREHOUSE_GUEST_API_URL"):return False
    try:return guest_request("/health").get("enabled",False)
    except RuntimeError:return False

def guest_page():
    st.subheader("Invited guest experiments")
    st.caption("Six policies · 6 SKUs · 3 DCs · 5 regions · 4 weeks · fixed seed 42")
    token=st.session_state.get("guest_token")
    if not token:
        with st.form("guest_login",clear_on_submit=True):
            password=st.text_input("Guest password",type="password",max_chars=256)
            if st.form_submit_button("Guest sign in"):
                try:
                    st.session_state["guest_token"]=guest_request("/login","POST",{"password":password})["token"];st.rerun()
                except RuntimeError as ex:st.error(str(ex))
        st.info("Public reference benchmarks remain available without a password.")
        return
    if st.button("Guest sign out"):
        try:guest_request("/logout","POST",token=token)
        except RuntimeError:pass
        st.session_state.pop("guest_token",None);st.rerun()
    try:
        job=guest_request("/status",token=token)["job"]
    except RuntimeError as ex:
        st.session_state.pop("guest_token",None);st.error(str(ex));st.button("Return to sign in");return
    pct=st.radio("Automated picking throughput", [80,100,120],format_func=lambda x:f"{x}%",horizontal=True)
    if st.button("Run six strategies",disabled=bool(job and job["status"]=="running"),type="primary"):
        try:guest_request("/run","POST",{"capacity_pct":pct},token);st.rerun()
        except RuntimeError as ex:st.error(str(ex))
    if job:
        st.write(f"Experiment: {job['capacity_pct']}% automated throughput · {job['status'].capitalize()}")
        if job["status"]=="running":
            st.info("Optimization is running. Allow up to 150 seconds.")
            st.button("Refresh experiment")
        elif job["status"]=="completed":
            data=job["result"];df=pd.DataFrame(data["comparison"])
            comparison(df,"guest")
            st.download_button("Download experiment results",df.to_csv(index=False),"guest_comparison.csv","text/csv")
        else:st.error(job.get("error","Experiment failed."))
