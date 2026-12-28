"""
One-time migration: promotes the flat budget.db schema to Bronze/Silver/Gold medallion.

Run with the app fully stopped:
    .venv/bin/python scripts/migrate_to_medallion.py

A backup is created automatically at budget.db.pre-medallion.bak before any changes.
"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config
from app.database.connection import Database
from app.pipeline.transform import TransformPipeline


def main():
    db_path = config.DB_PATH
    backup_path = Path(str(db_path) + ".pre-medallion.bak")

    if not Path(db_path).exists():
        print(f"ERROR: database not found at {db_path}")
        sys.exit(1)

    already_migrated = _check_already_migrated(db_path)
    if already_migrated:
        print("Database already migrated — silver.transactions exists. Exiting.")
        sys.exit(0)

    print(f"Backing up → {backup_path}")
    shutil.copy2(db_path, backup_path)

    db = Database(db_path)

    try:
        print("Step 1/6  Creating medallion schemas and tables...")
        # _initialize_schema() already ran in Database.__init__ — schemas exist.

        print("Step 2/6  Backfilling bronze.raw_transactions from root transactions...")
        db.execute("""
            INSERT INTO bronze.raw_transactions (source, source_id, raw_json, account_ref, ingested_at)
            SELECT
                'backfill',
                t.plaid_transaction_id,
                json_object(
                    'id',                  t.id::VARCHAR,
                    'plaid_transaction_id', t.plaid_transaction_id,
                    'account_id',           t.account_id::VARCHAR,
                    'date',                 t.date::VARCHAR,
                    'amount',               t.amount::VARCHAR,
                    'name',                 COALESCE(t.name, ''),
                    'merchant_name',        COALESCE(t.merchant_name, ''),
                    'category_primary',     COALESCE(t.category_primary, ''),
                    'category_detailed',    COALESCE(t.category_detailed, ''),
                    'user_category',        COALESCE(t.user_category, ''),
                    'pending',              t.pending::VARCHAR,
                    'is_transfer',          t.is_transfer::VARCHAR,
                    'is_income',            t.is_income::VARCHAR,
                    'notes',                COALESCE(t.notes, ''),
                    'created_at',           COALESCE(t.created_at::VARCHAR, ''),
                    'updated_at',           COALESCE(t.updated_at::VARCHAR, '')
                )::VARCHAR,
                a.plaid_account_id,
                COALESCE(t.created_at, now())
            FROM transactions t
            JOIN accounts a ON t.account_id = a.id
            ON CONFLICT (source, source_id) DO NOTHING
        """)
        bronze_txn_count = db.fetchone("SELECT COUNT(*) FROM bronze.raw_transactions")[0]
        print(f"          {bronze_txn_count} rows in bronze.raw_transactions")

        print("Step 3/6  Backfilling bronze.raw_accounts from root accounts...")
        db.execute("""
            INSERT INTO bronze.raw_accounts (source, account_id, raw_json, ingested_at)
            SELECT
                'backfill',
                a.plaid_account_id,
                json_object(
                    'id',                a.id::VARCHAR,
                    'plaid_item_id',     a.plaid_item_id::VARCHAR,
                    'plaid_account_id',  a.plaid_account_id,
                    'name',              COALESCE(a.name, ''),
                    'official_name',     COALESCE(a.official_name, ''),
                    'type',              COALESCE(a.type, ''),
                    'subtype',           COALESCE(a.subtype, ''),
                    'current_balance',   COALESCE(a.current_balance, 0)::VARCHAR,
                    'available_balance', COALESCE(a.available_balance, 0)::VARCHAR,
                    'currency_code',     COALESCE(a.currency_code, 'USD'),
                    'interest_rate',     COALESCE(a.interest_rate, 0)::VARCHAR,
                    'min_payment',       COALESCE(a.min_payment, 0)::VARCHAR,
                    'is_active',         a.is_active::VARCHAR,
                    'last_updated',      COALESCE(a.last_updated::VARCHAR, '')
                )::VARCHAR,
                COALESCE(a.last_updated, now())
            FROM accounts a
        """)
        bronze_acct_count = db.fetchone("SELECT COUNT(*) FROM bronze.raw_accounts")[0]
        print(f"          {bronze_acct_count} rows in bronze.raw_accounts")

        print("Step 4/6  Copying root tables → silver...")
        db.execute("INSERT INTO silver.accounts SELECT * FROM accounts ON CONFLICT (plaid_account_id) DO NOTHING")
        db.execute("INSERT INTO silver.transactions SELECT * FROM transactions ON CONFLICT (plaid_transaction_id) DO NOTHING")
        db.execute("INSERT INTO silver.balance_snapshots SELECT * FROM balance_snapshots ON CONFLICT (account_id, date) DO NOTHING")
        silver_txn = db.fetchone("SELECT COUNT(*) FROM silver.transactions")[0]
        silver_acct = db.fetchone("SELECT COUNT(*) FROM silver.accounts")[0]
        print(f"          silver: {silver_acct} accounts, {silver_txn} transactions")

        print("Step 5/6  Populating gold tables...")
        pipeline = TransformPipeline()
        pipeline.silver_to_gold(db)
        gold_months = db.fetchone("SELECT COUNT(*) FROM gold.monthly_summary")[0]
        print(f"          gold: {gold_months} months in monthly_summary")

        print("Step 6/6  Renaming root tables to _legacy_*...")
        db.execute("ALTER TABLE transactions      RENAME TO _legacy_transactions")
        db.execute("ALTER TABLE accounts          RENAME TO _legacy_accounts")
        db.execute("ALTER TABLE balance_snapshots RENAME TO _legacy_balance_snapshots")

        db.checkpoint()
        print("\nMigration complete.")
        print(f"Legacy tables retained as _legacy_transactions / _legacy_accounts / _legacy_balance_snapshots.")
        print(f"Backup at: {backup_path}")
        print("\nVerification queries:")
        print("  SELECT COUNT(*) FROM silver.transactions;")
        print("  SELECT COUNT(*) FROM gold.monthly_summary;")
        print("  SELECT * FROM gold.net_worth ORDER BY date DESC LIMIT 5;")

    except Exception as exc:
        import traceback
        print(f"\nERROR — migration failed:\n{traceback.format_exc()}")
        print(f"Database unchanged. Restore from backup if needed: {backup_path}")
        sys.exit(1)


def _check_already_migrated(db_path) -> bool:
    import duckdb
    try:
        conn = duckdb.connect(str(db_path), read_only=True)
        result = conn.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'silver' AND table_name = 'transactions'"
        ).fetchone()
        conn.close()
        return result[0] > 0
    except Exception:
        return False


if __name__ == "__main__":
    main()
