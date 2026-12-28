from datetime import date
import pandas as pd
from app.database.connection import Database


class BudgetTracker:
    def __init__(self, db: Database):
        self.db = db

    def get_budget_vs_actual(self, month: date) -> pd.DataFrame:
        first = month.replace(day=1)
        return self.db.df("""
            SELECT
                b.id,
                b.category,
                b.name,
                b.amount                                            AS budgeted,
                COALESCE(SUM(t.amount) FILTER (
                    WHERE NOT t.is_income AND NOT t.is_transfer
                ), 0)                                               AS actual,
                b.amount - COALESCE(SUM(t.amount) FILTER (
                    WHERE NOT t.is_income AND NOT t.is_transfer
                ), 0)                                               AS remaining,
                ROUND(COALESCE(SUM(t.amount) FILTER (
                    WHERE NOT t.is_income AND NOT t.is_transfer
                ), 0) / NULLIF(b.amount, 0) * 100, 1)              AS pct_used
            FROM budgets b
            LEFT JOIN silver.transactions t
                ON COALESCE(t.user_category, t.category_primary) = b.category
                AND DATE_TRUNC('month', t.date) = ?
            WHERE b.month = ?
            GROUP BY b.id, b.category, b.name, b.amount
            ORDER BY pct_used DESC NULLS LAST
        """, [first, first])

    def get_overall_budget_health(self, month: date) -> float:
        first = month.replace(day=1)
        row = self.db.fetchone("""
            SELECT
                SUM(COALESCE(actual, 0)) / NULLIF(SUM(budgeted), 0) * 100
            FROM (
                SELECT
                    b.amount AS budgeted,
                    COALESCE(SUM(t.amount) FILTER (
                        WHERE NOT t.is_income AND NOT t.is_transfer
                    ), 0) AS actual
                FROM budgets b
                LEFT JOIN silver.transactions t
                    ON COALESCE(t.user_category, t.category_primary) = b.category
                    AND DATE_TRUNC('month', t.date) = ?
                WHERE b.month = ?
                GROUP BY b.id, b.amount
            )
        """, [first, first])
        return round((row[0] or 0.0) if row else 0.0, 1)

    def get_over_budget_categories(self, month: date) -> list[str]:
        df = self.get_budget_vs_actual(month)
        if df.empty:
            return []
        return df[df["actual"] > df["budgeted"]]["category"].tolist()

    def suggest_budgets(self, target_month: date, lookback_months: int = 3) -> pd.DataFrame:
        """Return per-category avg spend from pre-aggregated gold table.

        Columns: category, suggested_amount, months_of_data.
        Only months strictly before target_month and within the lookback
        window are included, so in-progress spending is never averaged in.
        """
        return self.db.df(f"""
            SELECT
                category,
                ROUND(AVG(total), 2) AS suggested_amount,
                COUNT(*)             AS months_of_data
            FROM gold.category_spend
            WHERE month >= (DATE_TRUNC('month', CAST(? AS DATE))
                            - INTERVAL '{lookback_months} months')::DATE
              AND month  <   DATE_TRUNC('month', CAST(? AS DATE))::DATE
            GROUP BY category
            ORDER BY suggested_amount DESC
        """, [target_month, target_month])
