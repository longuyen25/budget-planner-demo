"""
Monthly summary and current-period analytics, read from the gold layer.

All reads go to gold.monthly_summary and gold.category_spend — pre-computed
aggregates that are full-refreshed by TransformPipeline.silver_to_gold() after
every sync or import batch. The dashboard never aggregates silver directly.

Exception: get_recent_transactions() reads silver.transactions because it returns
individual rows (not aggregates) and individual rows do not exist in the gold tables.
"""
from datetime import date
import pandas as pd
from app.database.connection import Database
from app.database.queries import get_setting

# Categories that represent unavoidable fixed obligations — the "keep the
# lights on" minimum, not total historical spending. An
# emergency fund covers this if income stops; it doesn't need to cover
# hobbies, shopping, or dining out, since that spending would simply stop
# in a real emergency.
_ESSENTIAL_CATEGORIES = [
    "Loan Payment", "Interest", "Daycare", "HOA Fees", "Electric",
    "Internet", "Water", "Home Services", "Healthcare", "Insurance",
    "Debt Payment Plan",
]


class MonthlySummaryEngine:
    """Reads pre-computed gold tables to power the dashboard summary panel."""
    def __init__(self, db: Database):
        self.db = db

    def get_monthly_totals(self, months: int = 12) -> pd.DataFrame:
        """Return income, expenses, and net for the past N months from gold.monthly_summary."""
        return self.db.df(f"""
            SELECT month, income, expenses, net
            FROM gold.monthly_summary
            WHERE month >= (CURRENT_DATE - INTERVAL '{months} months')::DATE
            ORDER BY month
        """)

    def get_monthly_pending_income(self, months: int = 12) -> pd.DataFrame:
        """Pending income by month, straight from silver (gold excludes pending on
        purpose - see _refresh_monthly_summary). In practice only the current,
        still-in-flight month has any rows here; past months have already settled."""
        return self.db.df(f"""
            SELECT DATE_TRUNC('month', date)::DATE AS month,
                   COALESCE(SUM(amount), 0) AS pending_income
            FROM silver.transactions
            WHERE is_income AND NOT is_transfer AND pending
              AND date >= (CURRENT_DATE - INTERVAL '{months} months')::DATE
            GROUP BY 1
        """)

    def get_current_month_summary(self) -> dict:
        """Return income/expenses/net for the current calendar month plus the top spend category."""
        row = self.db.fetchone("""
            SELECT income, expenses, net
            FROM gold.monthly_summary
            WHERE month = DATE_TRUNC('month', CURRENT_DATE)::DATE
        """)
        income    = row[0] if row else 0.0
        expenses  = row[1] if row else 0.0
        net       = row[2] if row else 0.0

        top_cat = self.db.fetchone("""
            SELECT category
            FROM gold.category_spend
            WHERE month = DATE_TRUNC('month', CURRENT_DATE)::DATE
            ORDER BY total DESC
            LIMIT 1
        """)

        # Pending income isn't in gold.monthly_summary (which excludes pending
        # rows on purpose, since the amount can still change before it posts) —
        # read it straight from silver so it can be surfaced separately.
        pending_row = self.db.fetchone("""
            SELECT COALESCE(SUM(amount), 0)
            FROM silver.transactions
            WHERE is_income AND NOT is_transfer AND pending
              AND DATE_TRUNC('month', date)::DATE = DATE_TRUNC('month', CURRENT_DATE)::DATE
        """)
        pending_income = pending_row[0] if pending_row and pending_row[0] else 0.0

        return {
            "income": income,
            "pending_income": pending_income,
            "total_income": income + pending_income,
            "expenses": expenses,
            "net": net,
            "largest_expense_category": top_cat[0] if top_cat else None,
        }

    def get_emergency_fund_status(self, target_months: int = 3, lookback_months: int = 3) -> dict:
        """Job-loss coverage target: `target_months` x the monthly gap between
        essential fixed expenses and Earner 2's income, which is assumed to
        continue.

        Essential-expense average is over the last `lookback_months` *complete*
        calendar months (current month excluded — it's partial and would
        understate the run-rate). Earner 2's monthly take-home is a manually
        maintained app_settings value (earner2_monthly_income), for income that
        is paid into an account this app does not track.

        Progress reads the balance of the account named in the
        emergency_fund_account setting,
        falling back to the cumulative transferred-in total if that account
        isn't linked yet.
        """
        placeholders = ",".join("?" for _ in _ESSENTIAL_CATEGORIES)
        avg_row = self.db.fetchone(f"""
            SELECT AVG(monthly_total) FROM (
                SELECT month, SUM(total) AS monthly_total
                FROM gold.category_spend
                WHERE category IN ({placeholders})
                  AND month < DATE_TRUNC('month', CURRENT_DATE)::DATE
                GROUP BY month
                ORDER BY month DESC LIMIT {lookback_months}
            )
        """, _ESSENTIAL_CATEGORIES)
        avg_essential_expenses = avg_row[0] if avg_row and avg_row[0] else 0.0

        earner2_income_raw = get_setting(self.db, "earner2_monthly_income")
        earner2_income = float(earner2_income_raw) if earner2_income_raw else 0.0

        monthly_gap = max(0.0, avg_essential_expenses - earner2_income)
        target = monthly_gap * target_months

        acct_row = self.db.fetchone(
            "SELECT current_balance FROM silver.accounts WHERE name = ?",
            [get_setting(self.db, "emergency_fund_account") or ""],
        )
        if acct_row and acct_row[0] is not None:
            current = acct_row[0]
        else:
            saved_row = self.db.fetchone("""
                SELECT SUM(amount) FROM silver.transactions
                WHERE COALESCE(user_category, category_primary, 'Other') = 'Emergency Savings'
                  AND NOT is_income AND NOT pending
            """)
            current = saved_row[0] if saved_row and saved_row[0] else 0.0

        pct = (current / target * 100) if target > 0 else 0.0
        return {
            "current": current,
            "target": target,
            "avg_essential_expenses": avg_essential_expenses,
            "earner2_income": earner2_income,
            "monthly_gap": monthly_gap,
            "pct": pct,
        }

    def get_savings_goal_status(self) -> dict:
        """Progress toward a savings goal, set with the savings_goal_account and
        savings_goal_target settings."""
        target = float(get_setting(self.db, "savings_goal_target") or 0.0)
        acct_row = self.db.fetchone(
            "SELECT current_balance FROM silver.accounts WHERE name = ?",
            [get_setting(self.db, "savings_goal_account") or ""],
        )
        current = acct_row[0] if acct_row and acct_row[0] is not None else 0.0
        pct = (current / target * 100) if target > 0 else 0.0
        return {"current": current, "target": target, "pct": pct}

    def get_recent_transactions(self, limit: int = 10) -> pd.DataFrame:
        """Return the N most recent transactions from silver for the dashboard feed.

        Reads silver directly (not gold) because gold tables hold aggregates only —
        individual transaction rows are not stored there.
        """
        return self.db.df(f"""
            SELECT t.date, a.name AS account, t.merchant_name, t.name,
                   COALESCE(t.user_category, t.category_primary) AS category,
                   t.amount, t.is_income, t.pending
            FROM silver.transactions t
            JOIN silver.accounts a ON t.account_id = a.id
            ORDER BY t.date DESC, t.id DESC
            LIMIT {limit}
        """)
