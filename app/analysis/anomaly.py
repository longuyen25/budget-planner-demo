from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional
import pandas as pd
import numpy as np

from app import config
from app.database.connection import Database


@dataclass
class AnomalyResult:
    transaction_id: int
    merchant: str
    amount: float
    category: str
    account_name: str
    expected_low: float
    expected_high: float
    severity: str
    message: str


class AnomalyDetector:
    def __init__(self, db: Database):
        self.db = db

    def detect(self, lookback_days: int = 30) -> list[AnomalyResult]:
        since = date.today() - timedelta(days=lookback_days)
        recent = self.db.df("""
            SELECT t.id, COALESCE(t.merchant_name, t.name) AS merchant,
                   t.amount, COALESCE(t.user_category, t.category_primary, 'Other') AS category,
                   COALESCE(a.name, 'Unknown') AS account_name
            FROM silver.transactions t
            LEFT JOIN silver.accounts a ON t.account_id = a.id
            WHERE t.date >= ? AND NOT t.is_income AND NOT t.is_transfer AND NOT t.pending
        """, [since])

        if recent.empty:
            return []

        history = self.db.df("""
            SELECT COALESCE(user_category, category_primary, 'Other') AS category, amount
            FROM silver.transactions
            WHERE NOT is_income AND NOT is_transfer AND NOT pending
        """)

        results = []
        for cat, group in history.groupby("category"):
            cat_recent = recent[recent["category"] == cat]
            if cat_recent.empty:
                continue
            n = len(group)
            if n < config.MIN_TRANSACTIONS_FOR_ANOMALY:
                low, high = _iqr_bounds(group["amount"])
            else:
                low, high = _zscore_bounds(group["amount"])

            for _, row in cat_recent.iterrows():
                if row["amount"] > high:
                    severity = "high" if row["amount"] > high * 1.5 else "mild"
                    results.append(AnomalyResult(
                        transaction_id=int(row["id"]),
                        merchant=row["merchant"],
                        amount=row["amount"],
                        category=cat,
                        account_name=row.get("account_name", "Unknown"),
                        expected_low=round(low, 2),
                        expected_high=round(high, 2),
                        severity=severity,
                        message=(
                            f"{row['merchant']} charged ${row['amount']:.2f} — "
                            f"unusually high for {cat} (typical: ${low:.2f}–${high:.2f})"
                        ),
                    ))
        return sorted(results, key=lambda r: r.amount, reverse=True)


def _zscore_bounds(series: pd.Series, z: float = 2.5) -> tuple[float, float]:
    mean, std = series.mean(), series.std()
    return max(0.0, mean - z * std), mean + z * std


def _iqr_bounds(series: pd.Series, k: float = 1.5) -> tuple[float, float]:
    q1, q3 = series.quantile(0.25), series.quantile(0.75)
    iqr = q3 - q1
    return max(0.0, q1 - k * iqr), q3 + k * iqr
