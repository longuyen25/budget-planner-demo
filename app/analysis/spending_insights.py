"""
Expense-cutting analysis engine.

All queries read from gold.* (pre-aggregated) except where individual
transaction detail is needed. Designed for the Spending Insights tab.
"""
from datetime import date
import pandas as pd
from app.database.connection import Database


class SpendingInsightsEngine:
    def __init__(self, db: Database):
        self.db = db

    # ── Cash flow ─────────────────────────────────────────────────────────────

    def get_cash_flow_trend(self, months: int = 6) -> dict:
        """Return cash-flow summary over the past N months.

        Returns a dict with:
          months_data     — DataFrame(month, income, expenses, net)
          deficit_months  — count of months where expenses > income
          avg_net         — mean monthly net over the window
          trend           — 'improving', 'worsening', or 'stable'
        """
        df = self.db.df(f"""
            SELECT month, income, expenses, net
            FROM gold.monthly_summary
            WHERE month >= (CURRENT_DATE - INTERVAL '{months} months')::DATE
              AND month < DATE_TRUNC('month', CURRENT_DATE)::DATE
            ORDER BY month
        """)
        if df.empty:
            return {"months_data": df, "deficit_months": 0, "avg_net": 0.0, "trend": "stable"}

        deficit_months = int((df["net"] < 0).sum())
        avg_net = float(df["net"].mean())

        # Trend: compare first half avg vs second half avg
        half = max(1, len(df) // 2)
        first_half = df.iloc[:half]["net"].mean()
        second_half = df.iloc[half:]["net"].mean()
        diff = second_half - first_half
        trend = "improving" if diff > 50 else "worsening" if diff < -50 else "stable"

        return {
            "months_data": df,
            "deficit_months": deficit_months,
            "avg_net": avg_net,
            "trend": trend,
        }

    # ── Spending creep ────────────────────────────────────────────────────────

    def get_spending_creep(self, comparison_months: int = 3) -> pd.DataFrame:
        """Categories where this month's spending exceeds the prior N-month average.

        Returns DataFrame sorted by dollar increase descending:
          category, avg_prior, this_month, change_dollars, change_pct
        Only returns categories with a meaningful increase (> $10).
        """
        df = self.db.df(f"""
            WITH current_month AS (
                SELECT category, total
                FROM gold.category_spend
                WHERE month = DATE_TRUNC('month', CURRENT_DATE)::DATE
            ),
            prior_avg AS (
                SELECT category, AVG(total) AS avg_prior
                FROM gold.category_spend
                WHERE month >= (CURRENT_DATE - INTERVAL '{comparison_months} months')::DATE
                  AND month < DATE_TRUNC('month', CURRENT_DATE)::DATE
                GROUP BY category
            )
            SELECT
                cm.category,
                COALESCE(p.avg_prior, 0.0)                                  AS avg_prior,
                cm.total                                                      AS this_month,
                cm.total - COALESCE(p.avg_prior, 0.0)                        AS change_dollars,
                CASE
                    WHEN COALESCE(p.avg_prior, 0.0) > 0
                    THEN ROUND((cm.total - p.avg_prior) / p.avg_prior * 100, 1)
                    ELSE 100.0
                END AS change_pct
            FROM current_month cm
            LEFT JOIN prior_avg p ON cm.category = p.category
            WHERE cm.total - COALESCE(p.avg_prior, 0.0) > 10
            ORDER BY change_dollars DESC
        """)
        return df

    # ── Category vs income ────────────────────────────────────────────────────

    def get_category_income_ratios(self) -> pd.DataFrame:
        """Return each category's spend as a % of this month's income.

        Returns DataFrame(category, total, pct_of_income) sorted by pct desc.
        Returns empty if income is zero (avoids division by zero).
        """
        income_row = self.db.fetchone("""
            SELECT income FROM gold.monthly_summary
            WHERE month = DATE_TRUNC('month', CURRENT_DATE)::DATE
        """)
        income = float(income_row[0]) if income_row and income_row[0] else 0.0
        if income <= 0:
            return pd.DataFrame(columns=["category", "total", "pct_of_income"])

        df = self.db.df(f"""
            SELECT
                category,
                total,
                ROUND(total / {income} * 100, 1) AS pct_of_income
            FROM gold.category_spend
            WHERE month = DATE_TRUNC('month', CURRENT_DATE)::DATE
            ORDER BY total DESC
        """)
        return df

    # ── Merchant concentration ────────────────────────────────────────────────

    def get_top_discretionary_merchants(self, n: int = 10) -> pd.DataFrame:
        """Return top N merchants by spend this month, with MoM change.

        Returns DataFrame(merchant, this_month, last_month, change_dollars).
        """
        df = self.db.df(f"""
            WITH this_mo AS (
                SELECT merchant, total AS this_month
                FROM gold.top_merchants
                WHERE month = DATE_TRUNC('month', CURRENT_DATE)::DATE
                ORDER BY this_month DESC
                LIMIT {n}
            ),
            last_mo AS (
                SELECT merchant, total AS last_month
                FROM gold.top_merchants
                WHERE month = DATE_TRUNC('month', (CURRENT_DATE - INTERVAL '1 month'))::DATE
            )
            SELECT
                t.merchant,
                t.this_month,
                COALESCE(l.last_month, 0.0) AS last_month,
                t.this_month - COALESCE(l.last_month, 0.0) AS change_dollars
            FROM this_mo t
            LEFT JOIN last_mo l ON t.merchant = l.merchant
            ORDER BY t.this_month DESC
        """)
        return df

    # ── Subscription total ────────────────────────────────────────────────────

    def get_recurring_summary(self) -> dict:
        """Return total monthly committed spend from recurring charges.

        Returns dict with total_monthly and items list from RecurringDetector.
        """
        from app.analysis.recurring import RecurringDetector
        items = [r for r in RecurringDetector(self.db).detect_recurring() if r.confidence >= 0.7]
        monthly_items = [r for r in items if r.frequency == "monthly"]
        # Annualise non-monthly items to a per-month equivalent
        freq_to_months = {"weekly": 52/12, "biweekly": 26/12, "monthly": 1,
                          "quarterly": 1/3, "annual": 1/12}
        total_monthly = sum(
            r.amount * freq_to_months.get(r.frequency, 1)
            for r in items
        )
        return {"total_monthly": total_monthly, "items": items}

    # ── Debt overview ─────────────────────────────────────────────────────────

    def get_debt_overview(self) -> dict:
        """Return total debt, monthly interest burn, minimums, and per-account rows."""
        df = self.db.df("""
            SELECT a.name, pi.institution_name,
                a.current_balance AS balance,
                COALESCE(a.interest_rate, 0.0) AS interest_rate,
                COALESCE(a.min_payment, 0.0) AS min_payment,
                a.balance_as_of
            FROM silver.accounts a
            JOIN plaid_items pi ON a.plaid_item_id = pi.id
            WHERE a.type IN ('credit', 'loan')
              AND a.is_active = TRUE
              AND a.current_balance > 0
            ORDER BY a.interest_rate DESC NULLS LAST
        """)
        if df.empty:
            return {"total_balance": 0.0, "monthly_interest": 0.0,
                    "total_min": 0.0, "accounts": df}
        total_balance = float(df["balance"].sum())
        monthly_interest = float((df["balance"] * df["interest_rate"] / 12).sum())
        total_min = float(df["min_payment"].sum())
        return {
            "total_balance": total_balance,
            "monthly_interest": monthly_interest,
            "total_min": total_min,
            "accounts": df,
        }

    def get_urgent_promos(self, days: int = 60) -> pd.DataFrame:
        """Return deferred-interest promos expiring within N days, sorted by urgency."""
        return self.db.df(f"""
            SELECT
                a.name AS account,
                p.promo_balance,
                p.promo_end_date,
                p.is_deferred_interest,
                DATEDIFF('day', CURRENT_DATE, p.promo_end_date) AS days_remaining,
                DATEDIFF('month', CURRENT_DATE, p.promo_end_date) AS months_remaining,
                ROUND(p.promo_balance /
                    NULLIF(DATEDIFF('month', CURRENT_DATE, p.promo_end_date), 0), 2
                ) AS monthly_needed
            FROM main.account_promos p
            JOIN silver.accounts a ON p.account_id = a.id
            WHERE p.promo_balance > 1.0
              AND p.promo_end_date IS NOT NULL
              AND DATEDIFF('day', CURRENT_DATE, p.promo_end_date) <= {days}
            ORDER BY p.is_deferred_interest DESC, p.promo_end_date
        """)

    # ── Discretionary patterns ────────────────────────────────────────────────

    # Merchants known to be discretionary/luxury splurges rather than necessities.
    # Keyword match is case-insensitive against the merchant name.
    _LUXURY_KEYWORDS = {
        "starbucks", "dunkin", "mcdonald", "burger king", "chipotle", "taco bell",
        "chick-fil-a", "subway", "panera", "peet's", "dutch bros", "caribou",
        "boba", "smoothie king", "jamba", "donut", "krispy kreme", "cinnabon",
        "amazon", "apple.com", "apple store", "etsy", "best buy", "nordstrom",
        "macy", "h&m", "zara", "shein", "asos",
        "netflix", "hulu", "spotify", "disney+", "peacock", "paramount",
        "youtube premium", "apple one", "amazon prime",
        "bowlero", "topgolf", "golf", "movie", "amc theatre", "regal", "fandango",
        "bar ", "brewery", "winery", "casino",
    }

    def get_discretionary_patterns(self, lookback_months: int = 3) -> pd.DataFrame:
        """Find recurring spending patterns in discretionary categories.

        Columns: merchant, category, txn_count, months_seen,
                 avg_visits_per_month, avg_per_visit, monthly_cost,
                 annual_projection, is_luxury
        Only merchants with 2+ transactions are included.
        """
        df = self.db.df(f"""
            WITH raw AS (
                SELECT
                    COALESCE(t.merchant_name, t.name)                              AS merchant,
                    COALESCE(t.user_category, t.category_primary, 'Other')         AS category,
                    t.amount,
                    DATE_TRUNC('month', t.date)::DATE                              AS month
                FROM silver.transactions t
                WHERE t.date >= (CURRENT_DATE - INTERVAL '{lookback_months} months')::DATE
                  AND NOT t.is_income AND NOT t.is_transfer AND NOT t.pending
                  AND LOWER(COALESCE(t.user_category, t.category_primary, '')) IN
                      ('dining', 'shopping', 'entertainment', 'subscription')
            )
            SELECT
                merchant,
                category,
                COUNT(*)                                                AS txn_count,
                COUNT(DISTINCT month)                                   AS months_seen,
                ROUND(COUNT(*) * 1.0 / {lookback_months}, 2)           AS avg_visits_per_month,
                ROUND(AVG(amount), 2)                                   AS avg_per_visit,
                ROUND(SUM(amount) / {lookback_months}, 2)              AS monthly_cost,
                ROUND(SUM(amount) / {lookback_months} * 12, 2)        AS annual_projection
            FROM raw
            GROUP BY merchant, category
            HAVING COUNT(*) >= 2
            ORDER BY annual_projection DESC
        """)
        if not df.empty:
            df["is_luxury"] = df["merchant"].str.lower().apply(
                lambda m: any(kw in m for kw in self._LUXURY_KEYWORDS)
            )
        return df

    # ── Action plan ───────────────────────────────────────────────────────────

    def get_action_plan(self) -> list[dict]:
        """Generate a prioritized list of up to 5 specific monthly actions.

        Each item: {priority, urgency ('critical'|'high'|'medium'), title, detail}
        """
        actions = []

        # 1. Deferred interest promos expiring within 60 days (critical)
        promos = self.get_urgent_promos(60)
        deferred = promos[promos["is_deferred_interest"] == True] if not promos.empty else promos
        for _, p in deferred.iterrows():
            days = int(p["days_remaining"])
            bal = float(p["promo_balance"])
            if days <= 30:
                urgency = "critical"
                title = f"Pay ${bal:,.2f} to {p['account']} — deferred interest expires in {days} days"
                detail = (f"If unpaid by {p['promo_end_date']}, the lender adds back ALL "
                          f"accumulated interest on the original purchase. Pay this first.")
            else:
                urgency = "high"
                mo = int(p["months_remaining"]) if p["months_remaining"] and p["months_remaining"] > 0 else 1
                monthly = round(bal / mo, 2)
                title = f"Pay ${monthly:,.2f}/mo to {p['account']} to clear ${bal:,.2f} promo"
                detail = f"Deferred interest expires {p['promo_end_date']} — {mo} months to clear it."
            actions.append({"urgency": urgency, "title": title, "detail": detail})

        # 2. Avalanche target: highest-APR account → put any surplus here
        debt = self.get_debt_overview()
        df = debt["accounts"]
        if not df.empty:
            top = df[df["interest_rate"] > 0].iloc[0] if not df[df["interest_rate"] > 0].empty else None
            if top is not None:
                apr = float(top["interest_rate"]) * 100
                monthly_int = float(top["balance"]) * float(top["interest_rate"]) / 12
                actions.append({
                    "urgency": "high",
                    "title": f"Direct any extra payment to {top['name']} ({apr:.2f}% APR)",
                    "detail": (f"This account costs ${monthly_int:,.2f}/mo in interest. "
                               f"Every extra $100 here saves ${apr/12:.2f} next month."),
                })

        # 3. Spending creep — top category to cut
        creep = self.get_spending_creep(3)
        non_transfer_creep = creep[~creep["category"].str.lower().str.contains("transfer|mortgage", na=False)]
        if not non_transfer_creep.empty:
            top_creep = non_transfer_creep.iloc[0]
            over = float(top_creep["change_dollars"])
            actions.append({
                "urgency": "medium",
                "title": f"Cut {top_creep['category']} spending by ${over:,.0f}",
                "detail": (f"You spent ${float(top_creep['this_month']):,.2f} this month vs "
                           f"${float(top_creep['avg_prior']):,.2f} average. "
                           f"Cutting to average frees ${over:,.0f}/mo for debt."),
            })

        # 4. Cash flow check — flag if currently in deficit
        cf = self.get_cash_flow_trend(3)
        avg_net = cf["avg_net"]
        if avg_net < -200:
            actions.append({
                "urgency": "critical" if avg_net < -1000 else "high",
                "title": f"Expenses exceed income by ${abs(avg_net):,.0f}/mo on average",
                "detail": ("While expenses > income, debt will grow regardless of payoff strategy. "
                           "Review the Spending Creep and Top Merchants sections to find cuts."),
            })

        return actions[:5]
