import pytest
from datetime import date, timedelta
from tests.conftest import insert_account, insert_transaction
from app.analysis.monthly_summary import MonthlySummaryEngine
from app.analysis.budget_tracker import BudgetTracker
from app.analysis.trends import TrendEngine
from app.database import queries
from app.database.schema import Budget
from app.pipeline.transform import TransformPipeline


def seed_months(db, account_id, months=6):
    """Insert 2 income + several expense transactions per month, then refresh gold."""
    today = date.today()
    for m in range(months):
        month_start = date(today.year, today.month, 1) - timedelta(days=30 * m)
        month_date = date(month_start.year, month_start.month, 1)

        insert_transaction(db, account_id, amount=3000.0, is_income=True,
                           category="INCOME", merchant="Direct Deposit",
                           txn_date=month_date, plaid_id=f"inc1_{m}")
        insert_transaction(db, account_id, amount=3000.0, is_income=True,
                           category="INCOME", merchant="Direct Deposit",
                           txn_date=date(month_date.year, month_date.month, 15),
                           plaid_id=f"inc2_{m}")
        insert_transaction(db, account_id, amount=200.0, category="FOOD_AND_DRINK",
                           merchant="Chipotle", txn_date=month_date, plaid_id=f"food1_{m}")
        insert_transaction(db, account_id, amount=150.0, category="FOOD_AND_DRINK",
                           merchant="Starbucks", txn_date=month_date, plaid_id=f"food2_{m}")
        insert_transaction(db, account_id, amount=100.0, category="TRANSPORTATION",
                           merchant="Shell", txn_date=month_date, plaid_id=f"gas_{m}")
    TransformPipeline().silver_to_gold(db)


class TestMonthlySummaryEngine:
    def test_monthly_totals_columns(self, db):
        acc_id = insert_account(db)
        seed_months(db, acc_id, months=3)
        engine = MonthlySummaryEngine(db)
        df = engine.get_monthly_totals(months=3)
        assert set(df.columns) >= {"income", "expenses", "net"}

    def test_income_greater_than_zero(self, db):
        acc_id = insert_account(db)
        seed_months(db, acc_id, months=1)
        engine = MonthlySummaryEngine(db)
        df = engine.get_monthly_totals(months=1)
        assert df["income"].sum() > 0

    def test_expenses_excludes_income(self, db):
        acc_id = insert_account(db)
        seed_months(db, acc_id, months=1)
        engine = MonthlySummaryEngine(db)
        df = engine.get_monthly_totals(months=1)
        assert df["expenses"].sum() > 0
        assert df["expenses"].sum() < df["income"].sum()

    def test_current_month_summary_keys(self, db):
        acc_id = insert_account(db)
        seed_months(db, acc_id, months=1)
        engine = MonthlySummaryEngine(db)
        summary = engine.get_current_month_summary()
        assert "income" in summary
        assert "expenses" in summary
        assert "net" in summary

    def test_recent_transactions_limit(self, db):
        acc_id = insert_account(db)
        seed_months(db, acc_id, months=2)
        engine = MonthlySummaryEngine(db)
        df = engine.get_recent_transactions(limit=5)
        assert len(df) <= 5

    def test_pending_excluded(self, db):
        acc_id = insert_account(db)
        insert_transaction(db, acc_id, amount=9999.0, pending=True, plaid_id="pend1")
        TransformPipeline().silver_to_gold(db)
        engine = MonthlySummaryEngine(db)
        df = engine.get_monthly_totals(months=1)
        assert df["expenses"].sum() == 0.0


class TestBudgetTracker:
    def _add_budget(self, db, month, category="FOOD_AND_DRINK", name="Dining", amount=500.0):
        queries.upsert_budget(db, Budget(name=name, category=category, month=month, amount=amount))

    def test_budget_vs_actual_columns(self, db):
        acc_id = insert_account(db)
        today = date.today()
        month = date(today.year, today.month, 1)
        self._add_budget(db, month)
        insert_transaction(db, acc_id, amount=200.0, category="FOOD_AND_DRINK",
                           txn_date=today, plaid_id="food_x")
        tracker = BudgetTracker(db)
        df = tracker.get_budget_vs_actual(month)
        assert set(df.columns) >= {"name", "category", "budgeted", "actual", "remaining", "pct_used"}

    def test_over_budget_detection(self, db):
        acc_id = insert_account(db)
        today = date.today()
        month = date(today.year, today.month, 1)
        self._add_budget(db, month, amount=100.0)
        insert_transaction(db, acc_id, amount=200.0, category="FOOD_AND_DRINK",
                           txn_date=today, plaid_id="over1")
        tracker = BudgetTracker(db)
        over = tracker.get_over_budget_categories(month)
        assert "FOOD_AND_DRINK" in over

    def test_overall_health_under_budget(self, db):
        acc_id = insert_account(db)
        today = date.today()
        month = date(today.year, today.month, 1)
        self._add_budget(db, month, amount=500.0)
        insert_transaction(db, acc_id, amount=100.0, category="FOOD_AND_DRINK",
                           txn_date=today, plaid_id="under1")
        tracker = BudgetTracker(db)
        health = tracker.get_overall_budget_health(month)
        assert health < 100.0

    def test_no_budgets_returns_empty(self, db):
        tracker = BudgetTracker(db)
        today = date.today()
        df = tracker.get_budget_vs_actual(date(today.year, today.month, 1))
        assert len(df) == 0


class TestTrendEngine:
    def test_top_merchants_columns(self, db):
        acc_id = insert_account(db)
        today = date.today()
        insert_transaction(db, acc_id, amount=50.0, merchant="Chipotle",
                           txn_date=today, plaid_id="t1")
        TransformPipeline().silver_to_gold(db)
        engine = TrendEngine(db)
        df = engine.top_merchants(date(today.year, today.month, 1))
        assert "merchant" in df.columns
        assert "total_spent" in df.columns

    def test_spending_by_category(self, db):
        acc_id = insert_account(db)
        today = date.today()
        month = date(today.year, today.month, 1)
        insert_transaction(db, acc_id, amount=100.0, category="FOOD_AND_DRINK",
                           txn_date=today, plaid_id="cat_food")
        insert_transaction(db, acc_id, amount=50.0, category="TRANSPORTATION",
                           txn_date=today, plaid_id="cat_trans")
        TransformPipeline().silver_to_gold(db)
        engine = TrendEngine(db)
        df = engine.spending_by_category(month)
        assert "category" in df.columns
        assert "total" in df.columns
        assert len(df) == 2

    def test_rolling_average_returns_series(self, db):
        acc_id = insert_account(db)
        seed_months(db, acc_id, months=4)
        engine = TrendEngine(db)
        df = engine.rolling_average("FOOD_AND_DRINK", window_months=3)
        assert len(df) > 0
        assert "rolling_avg" in df.columns
