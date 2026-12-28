import pytest
from datetime import date
from tests.conftest import insert_account, insert_transaction
from app.database import queries
from app.database.schema import Account, Budget


class TestSchema:
    def test_schema_creates_all_tables(self, db):
        tables = db.df("SELECT table_schema || '.' || table_name AS full_name FROM information_schema.tables")
        names = set(tables["full_name"].tolist())
        assert {
            "main.plaid_items", "main.budgets", "main.app_settings",
            "silver.transactions", "silver.accounts", "silver.balance_snapshots",
            "bronze.raw_transactions", "gold.monthly_summary",
        } <= names


class TestSettings:
    def test_save_and_get(self, db):
        queries.save_setting(db, "test_key", "test_value")
        assert queries.get_setting(db, "test_key") == "test_value"

    def test_overwrite(self, db):
        queries.save_setting(db, "k", "v1")
        queries.save_setting(db, "k", "v2")
        assert queries.get_setting(db, "k") == "v2"

    def test_missing_key_returns_none(self, db):
        assert queries.get_setting(db, "nonexistent") is None


class TestAccounts:
    def test_upsert_creates(self, db):
        acc_id = insert_account(db)
        assert acc_id > 0

    def test_upsert_updates_balance(self, db):
        acc_id = insert_account(db, balance=100.0)
        db.execute(
            "UPDATE silver.accounts SET current_balance = ? WHERE id = ?",
            [200.0, acc_id]
        )
        row = db.fetchone("SELECT current_balance FROM silver.accounts WHERE id = ?", [acc_id])
        assert row[0] == 200.0

    def test_get_active(self, db):
        insert_account(db)
        df = queries.get_active_accounts(db)
        assert len(df) == 1
        assert df.iloc[0]["name"] == "Test Checking"


class TestTransactions:
    def test_upsert_idempotent(self, db):
        acc_id = insert_account(db)
        insert_transaction(db, acc_id, plaid_id="txn_001", amount=50.0)
        insert_transaction(db, acc_id, plaid_id="txn_001", amount=75.0)
        count = db.fetchone("SELECT COUNT(*) FROM silver.transactions WHERE plaid_transaction_id = 'txn_001'")[0]
        assert count == 1

    def test_get_transactions_date_filter(self, db):
        acc_id = insert_account(db)
        today = date.today()
        insert_transaction(db, acc_id, txn_date=today, plaid_id="t1")
        insert_transaction(db, acc_id, txn_date=date(2000, 1, 1), plaid_id="t2")
        df = queries.get_transactions(db, start=today, end=today)
        assert len(df) == 1

    def test_remove_transaction(self, db):
        acc_id = insert_account(db)
        insert_transaction(db, acc_id, plaid_id="txn_del")
        queries.remove_transaction(db, "txn_del")
        count = db.fetchone("SELECT COUNT(*) FROM silver.transactions")[0]
        assert count == 0

    def test_update_category(self, db):
        acc_id = insert_account(db)
        insert_transaction(db, acc_id, plaid_id="txn_cat")
        txn_id = db.fetchone("SELECT id FROM silver.transactions WHERE plaid_transaction_id = 'txn_cat'")[0]
        queries.update_transaction_category(db, txn_id, "Dining Out")
        row = db.fetchone("SELECT user_category FROM silver.transactions WHERE id = ?", [txn_id])
        assert row[0] == "Dining Out"


class TestBudgets:
    def _make_budget(self, month, category="FOOD_AND_DRINK", name="Dining", amount=500.0):
        return Budget(name=name, category=category, month=month, amount=amount)

    def test_upsert_budget(self, db):
        month = date(2025, 4, 1)
        queries.upsert_budget(db, self._make_budget(month))
        row = db.fetchone("SELECT amount FROM budgets WHERE category = 'FOOD_AND_DRINK'")
        assert row[0] == 500.0

    def test_budget_unique_per_category_month(self, db):
        month = date(2025, 4, 1)
        queries.upsert_budget(db, self._make_budget(month, amount=500.0))
        queries.upsert_budget(db, self._make_budget(month, amount=600.0))
        count = db.fetchone("SELECT COUNT(*) FROM budgets")[0]
        assert count == 1
        row = db.fetchone("SELECT amount FROM budgets")
        assert row[0] == 600.0

    def test_delete_budget(self, db):
        month = date(2025, 4, 1)
        queries.upsert_budget(db, self._make_budget(month))
        budget_id = db.fetchone("SELECT id FROM budgets")[0]
        queries.delete_budget(db, budget_id)
        assert db.fetchone("SELECT COUNT(*) FROM budgets")[0] == 0
