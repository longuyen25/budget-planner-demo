"""
Medallion ETL pipeline: Bronze → Silver → Gold.

The pipeline is the only code path that writes to silver.transactions and gold.*.
All writes from external sources (CSV/OFX/PDF imports, manual Import Dialog)
go to bronze.raw_transactions first; the pipeline reads from there and propagates
the data upward through the layers.

Calling run(db) after every sync/import batch is the expected usage pattern.
Each step is idempotent:
  - bronze_to_silver uses ON CONFLICT DO UPDATE, so re-running it produces the
    same result regardless of how many times it has been called.
  - silver_to_gold does a full DELETE + INSERT of the gold tables on every call,
    so gold always reflects the exact current state of silver.
"""
import json
from app.database.connection import Database
from app.analysis.categorizer import normalize, guess_category, guess_merchant_name


class TransformPipeline:

    def run(self, db: Database, progress_cb=None) -> None:
        """Run the full pipeline: bronze → silver → dedup → gold."""
        from app.database.queries import remove_duplicate_transactions
        _p = progress_cb or (lambda msg: None)
        _p("Promoting transactions…")
        self.bronze_to_silver(db)
        _p("Deduplicating…")
        remove_duplicate_transactions(db)
        _p("Rebuilding reports…")
        self.silver_to_gold(db)
        _p(None)

    # ── Bronze → Silver ───────────────────────────────────────────────────────

    def bronze_to_silver(self, db: Database) -> None:
        """Promote all bronze rows to silver.

        Reads raw JSON from each bronze table, parses it, and upserts to the
        corresponding silver table. Unknown/orphaned account references are
        silently skipped — the rows remain in bronze and will be promoted once
        the account is added.
        """
        self._accounts_to_silver(db)
        self._transactions_to_silver(db)
        self._balance_snapshots_to_silver(db)

    def _accounts_to_silver(self, db: Database) -> None:
        """Upsert bronze account rows into silver.accounts.

        The conflict key is plaid_account_id (the stable account identifier).
        Only name, balances, and last_updated are refreshed on conflict — the
        account type and subtype are immutable once set.

        Note: in v0.0, accounts written via upsert_account() go directly to
        silver and do not pass through bronze. This method is used only for
        the medallion migration backfill path.
        """
        rows = db.df("SELECT raw_json FROM bronze.raw_accounts")
        for _, row in rows.iterrows():
            try:
                p = json.loads(row["raw_json"])
                db.execute("""
                    INSERT INTO silver.accounts (
                        id, plaid_item_id, plaid_account_id, name, official_name,
                        type, subtype, current_balance, available_balance,
                        currency_code, last_updated, is_active, interest_rate, min_payment
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (plaid_account_id) DO UPDATE SET
                        name              = excluded.name,
                        current_balance   = excluded.current_balance,
                        available_balance = excluded.available_balance,
                        last_updated      = excluded.last_updated
                """, [
                    p.get("id"), p.get("plaid_item_id"), p.get("plaid_account_id"),
                    p.get("name"), p.get("official_name"), p.get("type"),
                    p.get("subtype"), p.get("current_balance"), p.get("available_balance"),
                    p.get("currency_code", "USD"), p.get("last_updated"),
                    p.get("is_active", True), p.get("interest_rate"), p.get("min_payment"),
                ])
            except Exception:
                continue     # malformed JSON or schema mismatch — skip and continue

    def _transactions_to_silver(self, db: Database) -> None:
        """Upsert bronze transaction rows into silver.transactions.

        Account resolution differs by source:
          - source='plaid' (legacy) → account_ref is the plaid_account_id string;
                               look up the integer id from silver.accounts.
          - all other sources → account_ref is the integer account id cast to
                               string (set at import time by auto_importer or
                               import_dialog); parse back to int.

        Rows whose account cannot be resolved are skipped and left in bronze.
        They will be promoted on the next pipeline run once the account exists.

        The id column is intentionally omitted from the INSERT so DuckDB uses
        the sequence (nextval). Backfill rows from the migration script already
        exist in silver with their original ids, so ON CONFLICT handles them
        without needing to force a specific id.
        """
        rows = db.df("""
            SELECT bt.source, bt.raw_json, bt.account_ref
            FROM bronze.raw_transactions bt
        """)
        for _, row in rows.iterrows():
            try:
                p = json.loads(row["raw_json"])
                source = row["source"]
                account_ref = row["account_ref"]

                if source == "plaid":
                    # Legacy path: account_ref is the plaid_account_id string
                    acct = db.fetchone(
                        "SELECT id FROM silver.accounts WHERE plaid_account_id = ?",
                        [account_ref],
                    )
                    if acct is None:
                        continue   # account not yet synced — skip for now
                    account_id = acct[0]
                else:
                    # CSV/OFX/PDF imports store the integer account id as a string
                    try:
                        account_id = int(account_ref)
                    except (ValueError, TypeError):
                        continue
                    if not db.fetchone("SELECT 1 FROM silver.accounts WHERE id = ?", [account_id]):
                        continue   # referenced account was deleted — skip

                db.execute("""
                    INSERT INTO silver.transactions (
                        plaid_transaction_id, account_id, date, amount, name,
                        merchant_name, category_primary, category_detailed,
                        user_category, pending, is_transfer, is_income, notes,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (plaid_transaction_id) DO UPDATE SET
                        amount            = excluded.amount,
                        name              = excluded.name,
                        merchant_name     = excluded.merchant_name,
                        category_primary  = excluded.category_primary,
                        category_detailed = excluded.category_detailed,
                        pending           = excluded.pending,
                        updated_at        = now()
                """, [
                    p["plaid_transaction_id"], account_id,
                    p["date"], p["amount"], p["name"],
                    p.get("merchant_name") or guess_merchant_name(p["name"]),
                    # Re-guessed from the name every run (not frozen from ingestion
                    # time), so categorizer.py improvements apply retroactively
                    # without needing a one-off backfill that a later rebuild undoes.
                    p.get("category_primary") or guess_category(p["name"]),
                    p.get("category_detailed"), p.get("user_category"),
                    p.get("pending", False), p.get("is_transfer", False),
                    p.get("is_income", False), p.get("notes"),
                    p.get("created_at"), p.get("updated_at"),
                ])
            except Exception:
                continue

    def _balance_snapshots_to_silver(self, db: Database) -> None:
        """Balance snapshots go directly to silver (no bronze layer).

        They are written via upsert_balance_snapshot() at sync time.
        This method is a no-op placeholder for pipeline symmetry and future use.
        """
        pass

    # ── Silver → Gold ─────────────────────────────────────────────────────────

    def silver_to_gold(self, db: Database) -> None:
        """Full-refresh all four gold tables from the current state of silver.

        Each sub-method does DELETE FROM gold.* then INSERT … SELECT FROM silver.*.
        This keeps the logic simple — there is no incremental update or change
        tracking. At personal-use data volumes (< 10k transactions) the full
        refresh completes in milliseconds.
        """
        self._refresh_monthly_summary(db)
        self._refresh_category_spend(db)
        self._refresh_top_merchants(db)
        self._refresh_net_worth(db)

    def _refresh_monthly_summary(self, db: Database) -> None:
        """One row per calendar month: income, expenses, net, transaction_count.

        Pending transactions are excluded (pending=true means the charge hasn't
        posted yet and the amount may still change).
        Transfers are excluded from both income and expenses to prevent
        double-counting: a credit card payment appears as a debit from the
        checking account AND as a credit on the card statement AND as individual
        charges on the card — only the charges should count as real spend, and
        neither leg of the payment itself should count as income.
        """
        db.execute("DELETE FROM gold.monthly_summary")
        db.execute("""
            INSERT INTO gold.monthly_summary (month, income, expenses, net, transaction_count)
            SELECT
                DATE_TRUNC('month', date)::DATE                                                AS month,
                COALESCE(SUM(amount) FILTER (WHERE is_income AND NOT is_transfer), 0)          AS income,
                COALESCE(SUM(amount) FILTER (WHERE NOT is_income AND NOT is_transfer), 0)      AS expenses,
                COALESCE(SUM(amount) FILTER (WHERE is_income AND NOT is_transfer), 0)
                  - COALESCE(SUM(amount) FILTER (WHERE NOT is_income AND NOT is_transfer), 0)  AS net,
                COUNT(*)                                                                        AS transaction_count
            FROM silver.transactions
            WHERE NOT pending
            GROUP BY 1
        """)

    def _refresh_category_spend(self, db: Database) -> None:
        """One row per (month, category): total spend and transaction count.

        user_category takes priority over category_primary — if the user has
        manually re-categorised a transaction, that override is what appears
        in reports.
        Income and transfers are excluded; this table is spending-only.
        """
        db.execute("DELETE FROM gold.category_spend")
        db.execute("""
            INSERT INTO gold.category_spend (month, category, total, transaction_count)
            SELECT
                DATE_TRUNC('month', date)::DATE                        AS month,
                COALESCE(user_category, category_primary, 'Other')     AS category,
                SUM(amount)                                            AS total,
                COUNT(*)                                               AS transaction_count
            FROM silver.transactions
            WHERE NOT is_income AND NOT is_transfer AND NOT pending
            GROUP BY 1, 2
        """)

    def _refresh_top_merchants(self, db: Database) -> None:
        """One row per (month, merchant): total spend and transaction count.

        merchant_name (parser-cleaned merchant) is preferred over the raw
        transaction name. Falls back to name if merchant_name is NULL.
        """
        db.execute("DELETE FROM gold.top_merchants")
        db.execute("""
            INSERT INTO gold.top_merchants (month, merchant, total, transaction_count)
            SELECT
                DATE_TRUNC('month', date)::DATE     AS month,
                COALESCE(merchant_name, name)       AS merchant,
                SUM(amount)                         AS total,
                COUNT(*)                            AS transaction_count
            FROM silver.transactions
            WHERE NOT is_income AND NOT is_transfer AND NOT pending
            GROUP BY 1, 2
        """)

    def _refresh_net_worth(self, db: Database) -> None:
        """One row per date with a balance snapshot on file.

        Sign convention: credit and loan balances are stored as negative numbers
        in silver.balance_snapshots so that SUM(balance) across all accounts
        equals net worth directly — no special-casing needed in the query.

        total_assets    = sum of positive balances (depository, investment, manual)
        total_liabilities = absolute sum of negative balances (credit, loan)
        net_worth       = sum of all balances (positive assets + negative liabilities)
        """
        db.execute("DELETE FROM gold.net_worth")
        db.execute("""
            INSERT INTO gold.net_worth (date, total_assets, total_liabilities, net_worth)
            SELECT
                bs.date,
                COALESCE(SUM(bs.balance) FILTER (
                    WHERE sa.type IN ('depository', 'investment', 'manual')
                ), 0)                                                          AS total_assets,
                COALESCE(SUM(ABS(bs.balance)) FILTER (
                    WHERE sa.type IN ('credit', 'loan') AND bs.balance < 0
                ), 0)                                                          AS total_liabilities,
                COALESCE(SUM(bs.balance), 0)                                  AS net_worth
            FROM silver.balance_snapshots bs
            JOIN silver.accounts sa ON bs.account_id = sa.id
            GROUP BY bs.date
        """)
