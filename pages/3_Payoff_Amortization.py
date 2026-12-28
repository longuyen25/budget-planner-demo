"""Payoff Plan — recommended optimal method + full amortization across every strategy."""
from datetime import date

import plotly.graph_objects as go
import pandas as pd
import streamlit as st

from app.analysis.debt_payoff import (
    DebtAccount, PromoSegment, simulate, simulate_all, recommend_payoff,
    month_one_payments, ALL_STRATEGIES, STRATEGY_LABELS,
)
from app.analysis.debt_flow import recent_avg_paydown
from app.database.queries import get_debt_accounts, get_account_promos, update_account_debt_info

db = st.session_state.db

st.title("💳 Payoff Plan")

debt_df = get_debt_accounts(db)
if debt_df.empty:
    st.info("No credit/loan accounts with balances yet. Import statements on the Statements page.")
    st.stop()


# ── Build DebtAccount objects from imported balances + promos ──────────────────
def build_accounts(rate_overrides: dict, min_overrides: dict) -> list[DebtAccount]:
    today = date.today()
    objs = []
    for _, row in debt_df.iterrows():
        aid = int(row["id"])
        apr = rate_overrides.get(aid, float(row.get("interest_rate") or 0))
        min_pay = max(min_overrides.get(aid, float(row.get("min_payment") or 0)), 25.0)
        balance = float(row["balance"])
        if balance <= 0:
            continue

        promo_df = get_account_promos(db, aid)
        promos = []
        if not promo_df.empty:
            for _, p in promo_df.iterrows():
                end = p.get("promo_end_date")
                if end is not None and str(end) not in ("NaT", "None"):
                    if hasattr(end, "date"):
                        end = end.date()
                    months_rem = max(0, (end.year - today.year) * 12 + (end.month - today.month))
                else:
                    months_rem = None
                promos.append(PromoSegment(
                    balance=float(p["promo_balance"]),
                    months_remaining=months_rem,
                    is_deferred_interest=bool(p["is_deferred_interest"]),
                    description=str(p.get("description") or ""),
                ))
        regular = max(0.0, balance - sum(p.balance for p in promos))
        if apr <= 0 and not promos:
            continue
        objs.append(DebtAccount(
            id=aid, name=row["name"], institution=str(row.get("institution_name", "")),
            balance=regular, apr=apr, min_payment=min_pay, promos=promos,
        ))
    return objs


# ── APR / minimum overrides (auto-filled from statements; edit if needed) ──────
with st.expander("Adjust APR & minimum payments (auto-filled from statements)"):
    with st.form("rates"):
        rate_overrides, min_overrides = {}, {}
        for _, row in debt_df.iterrows():
            aid = int(row["id"])
            cc1, cc2, cc3 = st.columns([3, 2, 2])
            cc1.markdown(f"**{row['name']}** (${float(row['balance']):,.2f})")
            rate_overrides[aid] = cc2.number_input(
                "APR %", min_value=0.0, max_value=100.0,
                value=float(row.get("interest_rate") or 0) * 100, step=0.01,
                format="%.2f", key=f"apr_{aid}") / 100.0
            min_overrides[aid] = cc3.number_input(
                "Min $", min_value=0.0, value=float(row.get("min_payment") or 0),
                step=5.0, format="%.2f", key=f"min_{aid}")
        if st.form_submit_button("Save"):
            for aid in rate_overrides:
                update_account_debt_info(db, aid, rate_overrides[aid], min_overrides[aid])
            st.success("Saved.")

rate_overrides = {int(r["id"]): float(r.get("interest_rate") or 0) for _, r in debt_df.iterrows()}
min_overrides = {int(r["id"]): float(r.get("min_payment") or 0) for _, r in debt_df.iterrows()}

# ── Extra payment (auto-derived from your actual recent paydown) ───────────────
default_extra = recent_avg_paydown(db)
st.caption(f"Detected extra-above-minimums from your recent payments: **${default_extra:,.0f}/mo** "
           f"(override below to run what-ifs).")
extra = st.number_input("Extra monthly payment ($)", min_value=0.0,
                        value=float(max(default_extra, 0.0)), step=25.0)

accounts = build_accounts(rate_overrides, min_overrides)
if not accounts:
    st.warning("Set an APR above 0% for at least one account to compute a payoff plan.")
    st.stop()

# ── Recommended method banner ─────────────────────────────────────────────────
rec = recommend_payoff(accounts, float(extra))
st.subheader("✅ Recommended method")
box = st.success if rec.promo_protected else st.warning
box(f"**{STRATEGY_LABELS[rec.strategy]}** — {rec.reason}")
r1, r2, r3, r4 = st.columns(4)
r1.metric("Debt-free in", f"{rec.months} mo")
r2.metric("Total interest", f"${rec.total_interest:,.0f}")
r3.metric("Interest saved vs minimums", f"${rec.interest_saved_vs_min:,.0f}")
r4.metric("First card cleared", f"{rec.months_to_first_payoff} mo" if rec.months_to_first_payoff else "—")
for note in rec.promo_notes:
    st.write(f"• {note}")

st.divider()

# ── What to pay each card this month ──────────────────────────────────────────
st.subheader("What to pay each card this month")
pay_strategy = st.selectbox(
    "Payment method", ALL_STRATEGIES, index=ALL_STRATEGIES.index(rec.strategy),
    format_func=lambda k: STRATEGY_LABELS[k],
)
payments = month_one_payments(accounts, float(extra), pay_strategy)
total_min = sum(p["min_payment"] for p in payments)
total_extra = sum(p["extra_payment"] for p in payments)

b1, b2, b3 = st.columns(3)
b1.metric("Minimum due (all cards)", f"${total_min:,.0f}/mo", help="What you must pay just to stay current")
b2.metric("Extra toward payoff", f"${total_extra:,.0f}/mo")
b3.metric("Total this month", f"${total_min + total_extra:,.0f}/mo")

pay_df = pd.DataFrame(payments)
name_by_id = {a.id: a.name for a in accounts}
pay_df["Card"] = pay_df["id"].map(name_by_id)
pay_df = pay_df[pay_df["total"] > 0.005].sort_values("total", ascending=False)
view = pay_df[["Card", "balance", "min_payment", "extra_payment", "total"]].rename(columns={
    "balance": "Balance", "min_payment": "Minimum", "extra_payment": "Extra", "total": "Pay this month",
})
for col in ["Balance", "Minimum", "Extra", "Pay this month"]:
    view[col] = view[col].apply(lambda v: f"${v:,.2f}")
st.dataframe(view, width="stretch", hide_index=True)
st.caption("Minimum keeps each card current; the extra is steered by the chosen method "
           "(deferred-interest promos are always funded first). Next month, recompute as balances change.")

st.divider()

# ── All-strategy comparison ───────────────────────────────────────────────────
st.subheader("All strategies compared")
results = simulate_all(accounts, float(extra))
baseline = results["minimum_only"].total_interest
rows = []
for key in ALL_STRATEGIES:
    res = results[key]
    rows.append({
        "Strategy": STRATEGY_LABELS[key],
        "Months": res.months,
        "Total interest": f"${res.total_interest:,.0f}",
        "Interest saved vs minimums": f"${baseline - res.total_interest:,.0f}",
        "Promo deadlines safe": "✅" if not res.promo_warnings else "⚠️",
    })
st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

# ── Amortization for a chosen strategy ────────────────────────────────────────
st.subheader("Amortization schedule")
choice = st.selectbox(
    "Show schedule for", ALL_STRATEGIES,
    index=ALL_STRATEGIES.index(rec.strategy),
    format_func=lambda k: STRATEGY_LABELS[k],
)
result = results[choice]
sched = result.monthly_schedule
if sched.empty:
    st.info("Nothing to amortize.")
    st.stop()

# Aggregate per month across accounts.
by_month = sched.groupby("month").agg(
    interest=("interest", "sum"),
    principal=("principal", "sum"),
    payment=("payment", "sum"),
    balance=("balance", "sum"),
).reset_index()

fig = go.Figure()
fig.add_bar(x=by_month["month"], y=by_month["principal"], name="Principal", marker_color="#2e7d32")
fig.add_bar(x=by_month["month"], y=by_month["interest"], name="Interest", marker_color="#c62828")
fig.add_scatter(x=by_month["month"], y=by_month["balance"], name="Remaining balance",
                mode="lines", line=dict(color="#1565c0", width=2), yaxis="y2")
fig.update_layout(
    barmode="stack", height=380, margin=dict(t=20, b=40, l=0, r=0),
    legend=dict(orientation="h", y=1.1),
    yaxis=dict(title="Monthly payment", tickprefix="$"),
    yaxis2=dict(title="Balance", overlaying="y", side="right", tickprefix="$", showgrid=False),
    xaxis_title="Month",
)
st.plotly_chart(fig, width="stretch")

disp = by_month.copy()
for col in ["interest", "principal", "payment", "balance"]:
    disp[col] = disp[col].apply(lambda v: f"${v:,.2f}")
disp = disp.rename(columns={
    "month": "Month", "interest": "Interest", "principal": "Principal",
    "payment": "Payment", "balance": "Balance",
})
st.dataframe(disp, width="stretch", hide_index=True)
