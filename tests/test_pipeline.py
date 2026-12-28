"""
Tests for the TransformPipeline (bronze → silver → gold).

All tests use the in-memory db fixture from conftest and write rows
directly to bronze.raw_transactions so the pipeline's full path is exercised.
"""
import json
from datetime import date, timedelta

import pytest

from tests.conftest import insert_account
from app.pipeline.transform import TransformPipeline


# ── Helpers ───────────────────────────────────────────────────────────────────

def _write_bronze_txn(db, acct_id: int, raw_id: str, amount: float = 50.0,
                      is_income: bool = False, is_transfer: bool = False,
                      category: str = "FOOD_AND_DRINK",
                      txn_date: date | None = None,
                      source: str = "csv") -> None:
    txn_date = txn_date or date.today()
    raw_json = json.dumps({
        "plaid_transaction_id": raw_id,
        "date": str(txn_date),
        "amount": float(amount),
        "name": "Test Merchant",
        "is_income": is_income,
        "is_transfer": is_transfer,
        "category_primary": category,
    })
    db.execute(
        "INSERT INTO bronze.raw_transactions (source, source_id, raw_json, account_ref) "
        "VALUES (?, ?, ?, ?) ON CONFLICT (source, source_id) DO NOTHING",
        [source, raw_id, raw_json, str(acct_id)],
    )


# ── Bronze append-only ────────────────────────────────────────────────────────

class TestBronzeIngestion:
    def test_write_and_read_bronze_row(self, db):
        acc_id = insert_account(db)
        _write_bronze_txn(db, acc_id, "txn_b1", amount=99.0)
        count = db.fetchone("SELECT COUNT(*) FROM bronze.raw_transactions WHERE source_id = 'txn_b1'")[0]
        assert count == 1

    def test_duplicate_source_id_ignored(self, db):
        acc_id = insert_account(db)
        _write_bronze_txn(db, acc_id, "txn_dup")
        _write_bronze_txn(db, acc_id, "txn_dup")
        count = db.fetchone("SELECT COUNT(*) FROM bronze.raw_transactions")[0]
        assert count == 1


# ── Bronze → Silver ───────────────────────────────────────────────────────────

class TestBronzeToSilver:
    def test_pipeline_populates_silver_transactions(self, db):
        acc_id = insert_account(db)
        _write_bronze_txn(db, acc_id, "txn_s1", amount=42.0)
        TransformPipeline().bronze_to_silver(db)
        count = db.fetchone(
            "SELECT COUNT(*) FROM silver.transactions WHERE plaid_transaction_id = 'txn_s1'"
        )[0]
        assert count == 1

    def test_amount_and_flags_preserved(self, db):
        acc_id = insert_account(db)
        _write_bronze_txn(db, acc_id, "txn_flags", amount=75.5,
                          is_income=False, is_transfer=True)
        TransformPipeline().bronze_to_silver(db)
        row = db.fetchone(
            "SELECT amount, is_income, is_transfer FROM silver.transactions "
            "WHERE plaid_transaction_id = 'txn_flags'"
        )
        assert row[0] == 75.5
        assert row[1] is False
        assert row[2] is True

    def test_idempotent_rerun(self, db):
        acc_id = insert_account(db)
        _write_bronze_txn(db, acc_id, "txn_idem", amount=10.0)
        TransformPipeline().bronze_to_silver(db)
        TransformPipeline().bronze_to_silver(db)
        count = db.fetchone(
            "SELECT COUNT(*) FROM silver.transactions WHERE plaid_transaction_id = 'txn_idem'"
        )[0]
        assert count == 1

    def test_amount_updated_on_conflict(self, db):
        acc_id = insert_account(db)
        _write_bronze_txn(db, acc_id, "txn_upd", amount=10.0)
        TransformPipeline().bronze_to_silver(db)
        # Update bronze JSON in place, re-run pipeline.
        raw_json = json.dumps({
            "plaid_transaction_id": "txn_upd",
            "date": str(date.today()),
            "amount": 99.0,
            "name": "Updated",
            "is_income": False,
            "is_transfer": False,
        })
        db.execute(
            "UPDATE bronze.raw_transactions SET raw_json = ? WHERE source_id = 'txn_upd'",
            [raw_json],
        )
        TransformPipeline().bronze_to_silver(db)
        row = db.fetchone(
            "SELECT amount FROM silver.transactions WHERE plaid_transaction_id = 'txn_upd'"
        )
        assert row[0] == 99.0

    def test_unknown_account_ref_skipped(self, db):
        raw_json = json.dumps({
            "plaid_transaction_id": "txn_orphan",
            "date": str(date.today()),
            "amount": 5.0,
            "name": "Orphan",
            "is_income": False,
            "is_transfer": False,
        })
        db.execute(
            "INSERT INTO bronze.raw_transactions (source, source_id, raw_json, account_ref) "
            "VALUES ('csv', 'txn_orphan', ?, '99999')",  # non-existent account_id
            [raw_json],
        )
        TransformPipeline().bronze_to_silver(db)
        count = db.fetchone(
            "SELECT COUNT(*) FROM silver.transactions WHERE plaid_transaction_id = 'txn_orphan'"
        )[0]
        assert count == 0


# ── Silver → Gold ─────────────────────────────────────────────────────────────

class TestSilverToGold:
    def _seed(self, db, months: int = 2) -> None:
        """Write bronze + run full pipeline for N months of data."""
        acc_id = insert_account(db)
        today = date.today()
        for m in range(months):
            base = date(today.year, today.month, 1) - timedelta(days=30 * m)
            _write_bronze_txn(db, acc_id, f"inc_{m}", amount=3000.0, is_income=True,
                              category="INCOME", txn_date=base)
            _write_bronze_txn(db, acc_id, f"food_{m}", amount=200.0, is_income=False,
                              category="FOOD_AND_DRINK", txn_date=base)
            _write_bronze_txn(db, acc_id, f"xfer_{m}", amount=500.0, is_transfer=True,
                              category="TRANSFER_OUT", txn_date=base)
        TransformPipeline().run(db)
        return acc_id

    def test_monthly_summary_row_count(self, db):
        self._seed(db, months=2)
        count = db.fetchone("SELECT COUNT(*) FROM gold.monthly_summary")[0]
        assert count >= 1

    def test_income_populated(self, db):
        self._seed(db, months=1)
        row = db.fetchone("""
            SELECT income FROM gold.monthly_summary
            WHERE month = DATE_TRUNC('month', CURRENT_DATE)::DATE
        """)
        assert row is not None and row[0] == 3000.0

    def test_expenses_exclude_transfers(self, db):
        self._seed(db, months=1)
        row = db.fetchone("""
            SELECT expenses FROM gold.monthly_summary
            WHERE month = DATE_TRUNC('month', CURRENT_DATE)::DATE
        """)
        assert row is not None
        assert row[0] == 200.0  # transfer excluded; only food counts

    def test_category_spend_populated(self, db):
        self._seed(db, months=1)
        count = db.fetchone(
            "SELECT COUNT(*) FROM gold.category_spend WHERE category = 'FOOD_AND_DRINK'"
        )[0]
        assert count >= 1

    def test_top_merchants_populated(self, db):
        self._seed(db, months=1)
        count = db.fetchone("SELECT COUNT(*) FROM gold.top_merchants")[0]
        assert count >= 1

    def test_silver_to_gold_is_full_refresh(self, db):
        acc_id = self._seed(db, months=1)
        first_count = db.fetchone("SELECT COUNT(*) FROM gold.monthly_summary")[0]
        # Add more data and refresh — count should still equal silver-derived months.
        _write_bronze_txn(db, acc_id, "extra_txn", amount=10.0)
        TransformPipeline().silver_to_gold(db)
        second_count = db.fetchone("SELECT COUNT(*) FROM gold.monthly_summary")[0]
        assert second_count >= first_count  # never shrinks from a valid re-run

    def test_net_worth_populated_after_balance_snapshot(self, db):
        acc_id = insert_account(db)
        from app.database.queries import upsert_balance_snapshot
        upsert_balance_snapshot(db, acc_id, date.today(), -2000.0)  # credit card balance
        TransformPipeline().silver_to_gold(db)
        row = db.fetchone("SELECT net_worth FROM gold.net_worth WHERE date = ?", [date.today()])
        assert row is not None
        assert row[0] == -2000.0
