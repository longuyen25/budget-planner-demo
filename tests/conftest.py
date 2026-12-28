import pytest
import duckdb
from datetime import date, timedelta
from app.database.schema import SCHEMA_SQL
from app.database.connection import Database


class InMemoryDatabase(Database):
    """Database backed by in-memory DuckDB — no file I/O, isolated per test."""

    def __init__(self):
        self.conn = duckdb.connect(":memory:")
        self._initialize_schema()


@pytest.fixture
def db():
    return InMemoryDatabase()


def insert_account(db, plaid_item_id=1, plaid_account_id="acc_001", name="Test Checking",
                   acc_type="depository", subtype="checking", balance=1000.0):
    db.execute("""
        INSERT INTO plaid_items (item_id, institution_id, institution_name, access_token_enc, is_active)
        VALUES ('item_001', 'ins_001', 'Test Bank', '', true)
        ON CONFLICT (item_id) DO NOTHING
    """)
    db.execute("""
        INSERT INTO silver.accounts (plaid_item_id, plaid_account_id, name, type, subtype,
                              current_balance, available_balance, last_updated)
        VALUES (?, ?, ?, ?, ?, ?, ?, now())
        ON CONFLICT (plaid_account_id) DO NOTHING
    """, [plaid_item_id, plaid_account_id, name, acc_type, subtype, balance, balance])
    row = db.fetchone("SELECT id FROM silver.accounts WHERE plaid_account_id = ?", [plaid_account_id])
    return row[0]


def insert_transaction(db, account_id, amount=50.0, is_income=False, is_transfer=False,
                        category="FOOD_AND_DRINK", merchant="Chipotle",
                        txn_date=None, pending=False, plaid_id=None):
    txn_date = txn_date or date.today()
    plaid_id = plaid_id or f"txn_{txn_date}_{merchant}_{amount}"
    db.execute("""
        INSERT INTO silver.transactions
            (plaid_transaction_id, account_id, date, amount, name, merchant_name,
             category_primary, is_income, is_transfer, pending)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (plaid_transaction_id) DO NOTHING
    """, [plaid_id, account_id, txn_date, amount, merchant, merchant,
          category, is_income, is_transfer, pending])
