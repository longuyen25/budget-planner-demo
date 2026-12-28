import pytest
from datetime import date
from tests.conftest import insert_account, insert_transaction
from app.database import queries
from app.database.schema import Transaction


def _make_txn(plaid_id, account_id, amount=45.67, is_income=False):
    return Transaction(
        plaid_transaction_id=plaid_id,
        account_id=account_id,
        date=date.today(),
        amount=abs(amount),
        name="Test Merchant",
        merchant_name="Test Merchant",
        category_primary="FOOD_AND_DRINK",
        category_detailed="FOOD_AND_DRINK_RESTAURANTS",
        pending=False,
        is_income=is_income,
    )


class TestSyncLogic:
    def test_upsert_added_transaction(self, db):
        acc_id = insert_account(db)
        queries.upsert_transaction(db, _make_txn("new_txn_001", acc_id, 45.67))
        count = db.fetchone("SELECT COUNT(*) FROM silver.transactions")[0]
        assert count == 1

    def test_upsert_modified_updates_amount(self, db):
        acc_id = insert_account(db)
        queries.upsert_transaction(db, _make_txn("mod_txn", acc_id, 50.0))
        updated = Transaction(
            plaid_transaction_id="mod_txn",
            account_id=acc_id,
            date=date.today(),
            amount=75.0,
            name="Updated",
            merchant_name="Updated",
            category_primary="FOOD_AND_DRINK",
            category_detailed="FOOD_AND_DRINK_RESTAURANTS",
            pending=False,
        )
        queries.upsert_transaction(db, updated)
        row = db.fetchone("SELECT amount FROM silver.transactions WHERE plaid_transaction_id = 'mod_txn'")
        assert row[0] == 75.0

    def test_remove_transaction(self, db):
        acc_id = insert_account(db)
        insert_transaction(db, acc_id, plaid_id="remove_me")
        queries.remove_transaction(db, "remove_me")
        count = db.fetchone("SELECT COUNT(*) FROM silver.transactions")[0]
        assert count == 0

    def test_income_flag(self, db):
        acc_id = insert_account(db)
        queries.upsert_transaction(db, _make_txn("income_txn", acc_id, 3000.0, is_income=True))
        row = db.fetchone("SELECT is_income, amount FROM silver.transactions WHERE plaid_transaction_id = 'income_txn'")
        assert row[0] is True
        assert row[1] == 3000.0

    def test_balance_snapshot_upsert(self, db):
        acc_id = insert_account(db)
        today = date.today()
        queries.upsert_balance_snapshot(db, acc_id, today, 5000.0)
        queries.upsert_balance_snapshot(db, acc_id, today, 5100.0)
        row = db.fetchone("SELECT balance FROM silver.balance_snapshots WHERE account_id = ?", [acc_id])
        assert row[0] == 5100.0
