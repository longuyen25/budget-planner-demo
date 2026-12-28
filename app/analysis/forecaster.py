from datetime import date
from typing import Optional
import pandas as pd
import numpy as np

from app import config
from app.database.connection import Database


class Forecaster:
    def __init__(self, db: Database):
        self.db = db

    def forecast_month_end(self, category: str, as_of: Optional[date] = None) -> Optional[float]:
        as_of = as_of or date.today()
        days_elapsed = as_of.day
        days_in_month = _days_in_month(as_of)

        spent = self.db.fetchone("""
            SELECT SUM(amount)
            FROM silver.transactions
            WHERE COALESCE(user_category, category_primary) = ?
              AND DATE_TRUNC('month', date) = DATE_TRUNC('month', CURRENT_DATE)
              AND NOT is_income AND NOT is_transfer
        """, [category])
        current_spend = spent[0] or 0.0
        if days_elapsed == 0:
            return None
        return round(current_spend / days_elapsed * days_in_month, 2)

    def forecast_next_month(self, category: str) -> Optional[float]:
        history = self._get_monthly_history(category)
        if len(history) < config.MIN_MONTHS_FOR_FORECAST:
            return _rolling_mean(history)
        try:
            return _arima_forecast(history)
        except Exception:
            return _rolling_mean(history)

    def get_all_forecasts(self, as_of: Optional[date] = None) -> pd.DataFrame:
        as_of = as_of or date.today()
        categories = self.db.df("""
            SELECT DISTINCT COALESCE(user_category, category_primary, 'Other') AS category
            FROM silver.transactions
            WHERE NOT is_income AND NOT is_transfer
        """)["category"].tolist()

        rows = []
        for cat in categories:
            eom = self.forecast_month_end(cat, as_of)
            nxt = self.forecast_next_month(cat)
            rows.append({"category": cat, "eom_forecast": eom, "next_month_forecast": nxt})
        return pd.DataFrame(rows)

    def _get_monthly_history(self, category: str) -> list[float]:
        df = self.db.df("""
            SELECT SUM(amount) AS total
            FROM silver.transactions
            WHERE COALESCE(user_category, category_primary) = ?
              AND NOT is_income AND NOT is_transfer
            GROUP BY DATE_TRUNC('month', date)
            ORDER BY DATE_TRUNC('month', date)
        """, [category])
        return df["total"].tolist() if not df.empty else []


def _days_in_month(d: date) -> int:
    import calendar
    return calendar.monthrange(d.year, d.month)[1]


def _rolling_mean(history: list[float], window: int = 3) -> Optional[float]:
    if not history:
        return None
    return round(float(np.mean(history[-window:])), 2)


def _arima_forecast(history: list[float]) -> float:
    from statsmodels.tsa.arima.model import ARIMA
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = ARIMA(history, order=(1, 1, 0))
        result = model.fit()
        forecast = result.forecast(steps=1)
        return round(float(max(forecast[0], 0)), 2)
