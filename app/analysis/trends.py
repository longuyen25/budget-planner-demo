"""
Trend and historical analysis, read entirely from the gold layer.

All methods read from gold.category_spend, gold.top_merchants, or gold.net_worth —
pre-computed aggregates refreshed by TransformPipeline.silver_to_gold() after every
sync or import batch. No per-query aggregation over silver.transactions is performed.
"""
from datetime import date
import pandas as pd
from app.database.connection import Database


class TrendEngine:
    """Reads gold tables to power the Reports tab charts and tables."""
    def __init__(self, db: Database):
        self.db = db

    def rolling_average(self, category: str, window_months: int = 3) -> pd.DataFrame:
        """Monthly total and N-month rolling average for a single spend category."""
        return self.db.df(f"""
            SELECT month, total AS monthly_total,
                   AVG(total) OVER (
                       ORDER BY month
                       ROWS BETWEEN {window_months - 1} PRECEDING AND CURRENT ROW
                   ) AS rolling_avg
            FROM gold.category_spend
            WHERE category = ?
            ORDER BY month
        """, [category])

    def yoy_comparison(self, category: str) -> pd.DataFrame:
        """Monthly spend with the same-month-prior-year value and delta for year-over-year charts."""
        return self.db.df("""
            SELECT
                month,
                total AS monthly_total,
                LAG(total, 12) OVER (ORDER BY month) AS same_month_last_year,
                total - LAG(total, 12) OVER (ORDER BY month) AS yoy_delta
            FROM gold.category_spend
            WHERE category = ?
            ORDER BY month
        """, [category])

    def top_merchants(self, month: date, n: int = 10) -> pd.DataFrame:
        """Return the top N merchants by total spend for a given calendar month."""
        first = month.replace(day=1)
        return self.db.df(f"""
            SELECT merchant, total AS total_spent, transaction_count
            FROM gold.top_merchants
            WHERE month = ?
            ORDER BY total_spent DESC
            LIMIT {n}
        """, [first])

    def net_worth_over_time(self) -> pd.DataFrame:
        """Return all net-worth snapshots ordered by date for the net-worth chart."""
        return self.db.df("""
            SELECT date, net_worth
            FROM gold.net_worth
            ORDER BY date
        """)

    def category_trends(self) -> pd.DataFrame:
        """Month-over-month spend change per category using the two most recent complete months.

        Returns columns: category, current, prior, delta, pct_change, direction.
        Only categories with spend data in both months are returned, ordered by
        absolute delta descending so the biggest movers appear first.
        """
        df = self.db.df("""
            WITH ranked AS (
                SELECT category, month, total,
                       ROW_NUMBER() OVER (PARTITION BY category ORDER BY month DESC) AS rn
                FROM gold.category_spend
                WHERE month < DATE_TRUNC('month', CURRENT_DATE)
            )
            SELECT
                category,
                MAX(total) FILTER (WHERE rn = 1) AS current,
                MAX(total) FILTER (WHERE rn = 2) AS prior
            FROM ranked
            WHERE rn <= 2
            GROUP BY category
            HAVING MAX(total) FILTER (WHERE rn = 1) IS NOT NULL
               AND MAX(total) FILTER (WHERE rn = 2) IS NOT NULL
            ORDER BY ABS(MAX(total) FILTER (WHERE rn = 1)
                       - MAX(total) FILTER (WHERE rn = 2)) DESC
        """)
        if df.empty:
            return df
        df["delta"] = df["current"] - df["prior"]
        df["pct_change"] = (
            df["delta"] / df["prior"].replace(0, float("nan")) * 100
        ).round(1)
        df["direction"] = df["delta"].apply(lambda x: "up" if x > 0 else "down")
        return df

    def spending_by_category(self, month: date) -> pd.DataFrame:
        """Return total spend per category for a given calendar month, ordered by total descending."""
        first = month.replace(day=1)
        return self.db.df("""
            SELECT category, total
            FROM gold.category_spend
            WHERE month = ?
            ORDER BY total DESC
        """, [first])
