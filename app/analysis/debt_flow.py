"""
Debt trajectory: are you adding to credit-card debt (new charges) or paying it off
(payments)? Computed straight from credit-card transactions in silver.transactions.

  charges  = money that grew the balance  (is_income=false, not a transfer)
  payments = money that shrank the balance (is_income=true — payments and refunds)
  net_change = charges - payments  (positive = added to debt that month)

Only months with actual activity are returned, so a back-filled history with gaps
reads honestly instead of showing fabricated zeros.
"""
from typing import Optional

import pandas as pd

from app.database.queries import get_debt_accounts


def monthly_debt_flow(db) -> pd.DataFrame:
    """Per credit account per month: charges, payments, net_change."""
    df = db.df("""
        SELECT a.name AS account,
               date_trunc('month', t.date) AS month,
               SUM(CASE WHEN t.is_income = false AND t.is_transfer = false THEN t.amount ELSE 0 END) AS charges,
               SUM(CASE WHEN t.is_income = true THEN t.amount ELSE 0 END) AS payments
        FROM silver.transactions t
        JOIN silver.accounts a ON t.account_id = a.id
        WHERE a.type = 'credit'
        GROUP BY a.name, date_trunc('month', t.date)
        ORDER BY month, account
    """)
    if df.empty:
        return df
    df["month"] = pd.to_datetime(df["month"]).dt.date
    df["charges"] = df["charges"].astype(float)
    df["payments"] = df["payments"].astype(float)
    df["net_change"] = df["charges"] - df["payments"]
    return df


def balance_trajectory(db) -> pd.DataFrame:
    """Estimated end-of-month balance per card, reconstructed from monthly net change.

    Anchored to each card's current balance and walked backwards
    (balance_end[m-1] = balance_end[m] - net_change[m]), so it shows the running
    balance trajectory rather than just monthly deltas. Approximate — it assumes the
    parsed transactions account for the balance movement. Columns: account, month, balance.
    """
    flow = monthly_debt_flow(db)
    if flow.empty:
        return flow
    bals = db.df("SELECT name AS account, current_balance FROM silver.accounts WHERE type='credit'")
    current = {r["account"]: r["current_balance"] for _, r in bals.iterrows()}

    rows = []
    for card, g in flow.groupby("account"):
        cb = current.get(card)
        if cb is None or cb != cb:   # no known current balance → skip
            continue
        g = g.sort_values("month")
        months = list(g["month"])
        nets = list(g["net_change"])
        running = float(cb)
        est = {}
        for i in range(len(months) - 1, -1, -1):
            est[months[i]] = running
            running -= nets[i]
        for m in months:
            rows.append({"account": card, "month": m, "balance": max(0.0, round(est[m], 2))})
    return pd.DataFrame(rows)


def _by_month(flow: pd.DataFrame) -> pd.DataFrame:
    by = flow.groupby("month")[["charges", "payments"]].sum().reset_index().sort_values("month")
    by["net_change"] = by["charges"] - by["payments"]
    return by


def debt_flow_summary(db, lookback_months: int = 3) -> dict:
    """Overall recent trajectory + a plain-language verdict."""
    flow = monthly_debt_flow(db)
    empty = {
        "months": 0, "charges": 0.0, "payments": 0.0, "net": 0.0,
        "direction": "none", "verdict": "No credit-card activity found yet — drop in some statements.",
        "by_month": pd.DataFrame(),
    }
    if flow.empty:
        return empty

    by_month = _by_month(flow)
    recent = by_month.tail(lookback_months)
    n = len(recent)
    charges = float(recent["charges"].sum())
    payments = float(recent["payments"].sum())
    net = charges - payments

    if net > 1:
        direction = "adding"
        verdict = (f"Over the last {n} month{'s' if n != 1 else ''} you charged "
                   f"${charges:,.0f} and paid ${payments:,.0f} — net **+${net:,.0f} added** to your debt.")
    elif net < -1:
        direction = "paying_down"
        verdict = (f"Over the last {n} month{'s' if n != 1 else ''} you charged "
                   f"${charges:,.0f} and paid ${payments:,.0f} — net **−${abs(net):,.0f} paid down**. Keep going.")
    else:
        direction = "flat"
        verdict = (f"Over the last {n} month{'s' if n != 1 else ''} your charges and payments "
                   f"roughly cancelled out — you're treading water.")

    return {
        "months": n, "charges": charges, "payments": payments, "net": net,
        "direction": direction, "verdict": verdict, "by_month": by_month,
    }


def recent_avg_paydown(db, lookback_months: int = 3) -> float:
    """Estimate the extra-above-minimums the user has actually been paying each month.

    Seeds the payoff projection's "extra monthly payment". = average recent monthly
    card payments − total current minimums, floored at 0.
    """
    flow = monthly_debt_flow(db)
    if flow.empty:
        return 0.0
    by_month = _by_month(flow)
    avg_payments = float(by_month.tail(lookback_months)["payments"].mean())

    debts = get_debt_accounts(db)
    total_min = 0.0
    if not debts.empty and "min_payment" in debts.columns:
        total_min = float(debts["min_payment"].fillna(0).sum())

    return round(max(0.0, avg_payments - total_min), 2)
