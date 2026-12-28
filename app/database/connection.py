"""
DuckDB connection wrapper.

The Database class is the single point of contact between the application and
the DuckDB file. It owns the connection, initialises the schema on first open,
and runs additive column migrations on every subsequent open so existing
databases pick up new columns without a separate migration step.

Thread safety: DuckDB's default connection model is single-writer.
Background threads (AutoImporter) open their own duckdb.connect()
call rather than sharing this connection.
"""
import duckdb
import pandas as pd
from pathlib import Path
from typing import Optional
from .schema import SCHEMA_SQL


class Database:
    def __init__(self, path: str):
        self.path = path
        self.conn = self._connect(path)
        self._initialize_schema()

    @staticmethod
    def _connect(path: str):
        """Open the DuckDB file, recovering from a corrupted WAL if needed.

        DuckDB uses a Write-Ahead Log (.wal file) for crash safety. If the
        application was killed mid-write, the WAL can be left in a state that
        prevents reopening. Deleting it forces DuckDB to rebuild from the
        committed checkpoint — transactions in the WAL that weren't checkpointed
        are lost, but the database stays consistent.
        """
        try:
            return duckdb.connect(path)
        except Exception:
            wal = Path(path + ".wal")
            if wal.exists():
                wal.unlink()
                return duckdb.connect(path)
            raise

    # ── Query helpers ─────────────────────────────────────────────────────────

    def _reconnect(self) -> None:
        """Reopen the connection after an unexpected drop (e.g. DuckDB multi-connection bug)."""
        try:
            self.conn = self._connect(self.path)
        except Exception:
            pass

    def df(self, sql: str, params: Optional[list] = None) -> pd.DataFrame:
        """Execute sql and return results as a pandas DataFrame."""
        if getattr(self, '_closed', False):
            return pd.DataFrame()
        try:
            return self.conn.execute(sql, params or []).df()
        except duckdb.ConnectionException:
            self._reconnect()
            return self.conn.execute(sql, params or []).df()

    def fetchone(self, sql: str, params: Optional[list] = None) -> Optional[tuple]:
        """Execute sql and return the first row, or None if no rows matched."""
        if getattr(self, '_closed', False):
            return None
        try:
            return self.conn.execute(sql, params or []).fetchone()
        except duckdb.ConnectionException:
            self._reconnect()
            return self.conn.execute(sql, params or []).fetchone()

    def execute(self, sql: str, params: Optional[list] = None) -> None:
        """Execute sql with no return value (INSERT / UPDATE / DELETE / DDL)."""
        if getattr(self, '_closed', False):
            return
        try:
            self.conn.execute(sql, params or [])
        except duckdb.ConnectionException:
            self._reconnect()
            self.conn.execute(sql, params or [])

    def executemany(self, sql: str, rows: list) -> None:
        """Execute sql once per row in rows (bulk insert)."""
        if getattr(self, '_closed', False):
            return
        try:
            self.conn.executemany(sql, rows)
        except duckdb.ConnectionException:
            self._reconnect()
            self.conn.executemany(sql, rows)

    def lastrowid(self, table: str) -> Optional[int]:
        """Return the current MAX(id) for table — used after an INSERT."""
        row = self.conn.execute(f"SELECT MAX(id) FROM {table}").fetchone()
        return row[0] if row else None

    # ── Checkpointing ─────────────────────────────────────────────────────────

    def checkpoint(self) -> None:
        """Flush the WAL to the main database file.

        Called explicitly after bulk operations (migration script) to ensure
        data is durably written before the process exits. Silently swallowed
        if another writer holds the lock — DuckDB will checkpoint automatically
        when the connection closes.
        """
        try:
            self.conn.execute("CHECKPOINT")
        except Exception:
            pass

    def close(self) -> None:
        """Checkpoint then close. Called by the main window on shutdown."""
        self._closed = True
        try:
            self.conn.execute("CHECKPOINT")
        except Exception:
            pass
        self.conn.close()

    # ── Schema management ─────────────────────────────────────────────────────

    def _initialize_schema(self) -> None:
        """Run the full DDL (all CREATE TABLE / CREATE SCHEMA IF NOT EXISTS).

        SCHEMA_SQL uses IF NOT EXISTS on every statement so it is safe to
        re-run on an existing database — it will skip tables/schemas that
        already exist and only create what's missing.
        """
        self.conn.execute(SCHEMA_SQL)
        self._migrate()

    def _migrate(self) -> None:
        """Apply additive ALTER TABLE migrations introduced after the initial release.

        Each migration is an ADD COLUMN IF NOT EXISTS — safe to re-run on
        databases that already have the column. New columns added here appear
        automatically on the next app launch without any user action.
        """
        migrations = [
            # Added in v0.0 to support interest rate and min payment tracking
            "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS interest_rate DOUBLE",
            "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS min_payment DOUBLE",
            # Added in v0.0 (vestigial column — plaid_items retained for schema compat)
            "ALTER TABLE plaid_items ADD COLUMN IF NOT EXISTS last_balance_checked_at TIMESTAMP",
            # Added to track when current_balance was last captured from a real statement
            "ALTER TABLE silver.accounts ADD COLUMN IF NOT EXISTS balance_as_of DATE",
            # Marks an income transaction (bonus, gift, one-off reimbursement) as
            # excluded from the recurring-income average the Cash Flow tab computes.
            "ALTER TABLE silver.transactions ADD COLUMN IF NOT EXISTS is_one_time BOOLEAN DEFAULT false",
        ]
        for sql in migrations:
            try:
                self.conn.execute(sql)
            except Exception:
                pass

        self._migrate_drop_legacy_account_fks()
        self._migrate_dismissed_merchants_add_amount()

    def _migrate_dismissed_merchants_add_amount(self) -> None:
        """Rebuild cash_flow_dismissed_merchants if it predates the amount column.

        Early versions could only dismiss an entire merchant; two same-named
        recurring items (e.g. two payroll contributions that normalize to the same
        name once account digits are stripped) needed dismissing independently, so
        the table gained an `amount` column and a new (merchant, amount) unique key.
        """
        cols = {c[0] for c in self.conn.execute(
            "SELECT * FROM cash_flow_dismissed_merchants LIMIT 0"
        ).description}
        if "amount" in cols:
            return
        self.conn.execute("""
            CREATE TABLE cash_flow_dismissed_merchants_new (
                id           INTEGER DEFAULT nextval('seq_cash_flow_dismissed') PRIMARY KEY,
                merchant     VARCHAR NOT NULL,
                amount       DOUBLE,
                dismissed_at TIMESTAMP DEFAULT now(),
                UNIQUE (merchant, amount)
            )
        """)
        self.conn.execute("""
            INSERT INTO cash_flow_dismissed_merchants_new (merchant, amount, dismissed_at)
            SELECT merchant, NULL, dismissed_at FROM cash_flow_dismissed_merchants
        """)
        self.conn.execute("DROP TABLE cash_flow_dismissed_merchants")
        self.conn.execute(
            "ALTER TABLE cash_flow_dismissed_merchants_new RENAME TO cash_flow_dismissed_merchants"
        )

    # Tables whose account_id/... column carries a stale FK to the legacy top-level
    # accounts(id) table, keyed to a rebuild matching their current schema.py DDL
    # (all four are FK-free in schema.py — silver.accounts ids are what's actually
    # written to them by folder_ingest/auto_importer/import_dialog).
    _LEGACY_FK_REBUILD_DDL = {
        "account_promos": """
            CREATE TABLE account_promos_new (
                id                   INTEGER DEFAULT nextval('seq_account_promos') PRIMARY KEY,
                account_id           INTEGER NOT NULL,
                promo_balance        DOUBLE NOT NULL,
                promo_apr            DOUBLE NOT NULL DEFAULT 0.0,
                promo_end_date       DATE,
                is_deferred_interest BOOLEAN NOT NULL DEFAULT false,
                description          VARCHAR
            )
        """,
        "balance_snapshots": """
            CREATE TABLE balance_snapshots_new (
                id          INTEGER DEFAULT nextval('seq_balance_snapshots') PRIMARY KEY,
                account_id  INTEGER NOT NULL,
                date        DATE NOT NULL,
                balance     DOUBLE NOT NULL,
                UNIQUE(account_id, date)
            )
        """,
        "imported_files": """
            CREATE TABLE imported_files_new (
                id          INTEGER DEFAULT nextval('seq_imported_files') PRIMARY KEY,
                filepath    VARCHAR UNIQUE NOT NULL,
                filename    VARCHAR NOT NULL,
                account_id  INTEGER,
                imported_at TIMESTAMP DEFAULT now(),
                txn_count   INTEGER DEFAULT 0,
                status      VARCHAR DEFAULT 'imported'
            )
        """,
        "file_account_mappings": """
            CREATE TABLE file_account_mappings_new (
                id           INTEGER DEFAULT nextval('seq_file_account_mappings') PRIMARY KEY,
                filename_key VARCHAR UNIQUE NOT NULL,
                account_id   INTEGER NOT NULL,
                created_at   TIMESTAMP DEFAULT now()
            )
        """,
        "transactions": """
            CREATE TABLE transactions_new (
                id                      INTEGER DEFAULT nextval('seq_transactions') PRIMARY KEY,
                plaid_transaction_id    VARCHAR UNIQUE NOT NULL,
                account_id              INTEGER NOT NULL,
                date                    DATE NOT NULL,
                amount                  DOUBLE NOT NULL,
                name                    VARCHAR NOT NULL,
                merchant_name           VARCHAR,
                category_primary        VARCHAR,
                category_detailed       VARCHAR,
                user_category           VARCHAR,
                pending                 BOOLEAN DEFAULT false,
                is_transfer             BOOLEAN DEFAULT false,
                is_income               BOOLEAN DEFAULT false,
                notes                   VARCHAR,
                created_at              TIMESTAMP DEFAULT now(),
                updated_at              TIMESTAMP DEFAULT now()
            )
        """,
    }

    def _migrate_drop_legacy_account_fks(self) -> None:
        """Rebuild any table still carrying a stale FK to the legacy accounts(id).

        DuckDB can't ALTER TABLE ... DROP CONSTRAINT, so a database created before
        schema.py dropped these FKs keeps enforcing them forever. That silently
        breaks any write for an account that only exists in silver.accounts (which
        is every account folder_ingest/auto_importer auto-creates today) — inserts
        into imported_files, account_promos, etc. for that account raise a FK
        ConstraintException. Detect and rebuild each affected table to match its
        current FK-free schema.py definition, preserving all rows.
        """
        stale = self.conn.execute("""
            SELECT DISTINCT table_name FROM duckdb_constraints()
            WHERE constraint_type = 'FOREIGN KEY'
              AND constraint_text LIKE '%REFERENCES accounts(id)%'
        """).fetchall()
        for (table,) in stale:
            ddl = self._LEGACY_FK_REBUILD_DDL.get(table)
            if not ddl:
                continue
            cols = self.conn.execute(f"SELECT * FROM {table} LIMIT 0").description
            col_list = ", ".join(c[0] for c in cols)
            self.conn.execute(ddl)
            self.conn.execute(f"INSERT INTO {table}_new ({col_list}) SELECT {col_list} FROM {table}")
            self.conn.execute(f"DROP TABLE {table}")
            self.conn.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
