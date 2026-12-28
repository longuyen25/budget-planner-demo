"""Debt Trajectory — are you adding to debt or paying it off? Plus checking↔card matching."""
import plotly.graph_objects as go
import pandas as pd
import streamlit as st

from app.analysis.debt_flow import monthly_debt_flow, debt_flow_summary, balance_trajectory
from app.analysis.payment_matcher import match_cc_payments

db = st.session_state.db

st.title("📉 Debt Trajectory")

summary = debt_flow_summary(db)

if summary["direction"] == "none":
    st.info(summary["verdict"])
    st.stop()

# ── Verdict ───────────────────────────────────────────────────────────────────
if summary["direction"] == "adding":
    st.error(summary["verdict"])
elif summary["direction"] == "paying_down":
    st.success(summary["verdict"])
else:
    st.warning(summary["verdict"])

c1, c2, c3 = st.columns(3)
c1.metric("Charges (recent)", f"${summary['charges']:,.0f}")
c2.metric("Payments (recent)", f"${summary['payments']:,.0f}")
c3.metric("Net change", f"${summary['net']:,.0f}", delta=f"{'＋adding' if summary['net'] > 0 else '−paying down'}")

st.divider()

# ── Charges vs payments per month (overall) ───────────────────────────────────
by_month = summary["by_month"]
st.subheader("Charges vs. payments by month")
fig = go.Figure()
fig.add_bar(x=by_month["month"].astype(str), y=by_month["charges"], name="Charges", marker_color="#c62828")
fig.add_bar(x=by_month["month"].astype(str), y=by_month["payments"], name="Payments", marker_color="#2e7d32")
fig.add_scatter(x=by_month["month"].astype(str), y=by_month["net_change"], name="Net change",
                mode="lines+markers", line=dict(color="#1565c0", width=2))
fig.update_layout(barmode="group", height=360, yaxis_tickprefix="$",
                  margin=dict(t=20, b=40, l=0, r=0), legend=dict(orientation="h", y=1.1))
st.plotly_chart(fig, width="stretch")
st.caption("Months with no statement data are simply absent — gaps are not shown as zero.")

# ── Monthly trend by card ─────────────────────────────────────────────────────
flow = monthly_debt_flow(db)
flow["month_str"] = flow["month"].astype(str)
cards = sorted(flow["account"].unique())

st.subheader("Monthly trend by card")

view = st.radio(
    "View", ["Monthly net change", "Running balance"], horizontal=True,
    captions=["Above $0 = added debt that month; below = paid it down",
              "Estimated balance on each card over time"],
)

fig_net = go.Figure()
if view == "Monthly net change":
    for card in cards:
        cf = flow[flow["account"] == card].sort_values("month")
        fig_net.add_scatter(x=cf["month_str"], y=cf["net_change"], name=card, mode="lines+markers")
    fig_net.add_hline(y=0, line_dash="dash", line_color="#888")
    fig_net.update_layout(yaxis_title="Net change")
else:
    traj = balance_trajectory(db)
    traj["month_str"] = traj["month"].astype(str)
    for card in sorted(traj["account"].unique()):
        cf = traj[traj["account"] == card].sort_values("month")
        fig_net.add_scatter(x=cf["month_str"], y=cf["balance"], name=card, mode="lines+markers")
    fig_net.update_layout(yaxis_title="Estimated balance")
fig_net.update_layout(height=420, yaxis_tickprefix="$", margin=dict(t=20, b=40, l=0, r=0),
                      legend=dict(orientation="h", y=-0.25, font=dict(size=10)))
st.plotly_chart(fig_net, width="stretch")
st.caption("Click a card in the legend to show/hide it.")

# Drill into one card: charges vs payments vs net, month by month.
card = st.selectbox("Drill into a card", cards)
cf = flow[flow["account"] == card].sort_values("month")
fig_card = go.Figure()
fig_card.add_bar(x=cf["month_str"], y=cf["charges"], name="Charges (added)", marker_color="#c62828")
fig_card.add_bar(x=cf["month_str"], y=cf["payments"], name="Payments (paid off)", marker_color="#2e7d32")
fig_card.add_scatter(x=cf["month_str"], y=cf["net_change"], name="Net change",
                     mode="lines+markers", line=dict(color="#1565c0", width=2))
fig_card.update_layout(barmode="group", height=340, yaxis_tickprefix="$",
                       margin=dict(t=20, b=40, l=0, r=0), legend=dict(orientation="h", y=1.12))
st.plotly_chart(fig_card, width="stretch")
ch, pa = float(cf["charges"].sum()), float(cf["payments"].sum())
net = ch - pa
if net > 0:
    st.markdown(f"**{card}** — across all imported months: charged ${ch:,.0f}, paid ${pa:,.0f} → "
                f"net **+${net:,.0f} added**.")
else:
    st.markdown(f"**{card}** — across all imported months: charged ${ch:,.0f}, paid ${pa:,.0f} → "
                f"net **−${abs(net):,.0f} paid down**.")

# Totals across every card.
with st.expander("All cards — totals"):
    per_card = flow.groupby("account")[["charges", "payments", "net_change"]].sum().reset_index()
    per_card = per_card.sort_values("net_change", ascending=False).rename(columns={
        "account": "Card", "charges": "Total charged", "payments": "Total paid", "net_change": "Net change",
    })
    for col in ["Total charged", "Total paid", "Net change"]:
        per_card[col] = per_card[col].apply(lambda v: f"${v:,.0f}")
    st.dataframe(per_card, width="stretch", hide_index=True)

st.divider()

# ── Matched payments (checking ↔ card) ────────────────────────────────────────
st.subheader("Matched payments")
st.caption("Each credit-card payment matched to the checking-account withdrawal that funded it.")
matches = match_cc_payments(db)
if matches.empty:
    st.info("No checking↔card payment matches found yet. Import both your checking and "
            "credit-card statements so payments can be reconciled.")
else:
    total_matched = float(matches["amount"].sum())
    mc1, mc2 = st.columns(2)
    mc1.metric("Payments matched", len(matches))
    mc2.metric("Total reconciled", f"${total_matched:,.0f}")
    view = matches[["matched_on", "amount", "checking_account", "card_account", "confidence"]].copy()
    view = view.rename(columns={
        "matched_on": "Date", "amount": "Amount", "checking_account": "From (checking)",
        "card_account": "To (card)", "confidence": "Confidence",
    })
    view["Amount"] = view["Amount"].apply(lambda v: f"${v:,.2f}")
    view["Confidence"] = view["Confidence"].apply(lambda v: f"{v*100:.0f}%")
    st.dataframe(view, width="stretch", hide_index=True)
