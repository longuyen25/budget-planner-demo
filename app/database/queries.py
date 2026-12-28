"""
Data-access functions for the Budget Planner database.

All public functions in this module accept a Database instance as their first
argument and map directly to single SQL operations or small composites.

Design rules:
  - No business logic here — pure data access only.
  - Writes use ON CONFLICT upsert patterns so all callers are safe to call
    multiple times without creating duplicates.
  - Delete functions are hard-deletes.
  - All silver-layer reads/writes reference silver.accounts, silver.transactions,
    etc. The legacy root tables (accounts, transactions) from before the medallion
    migration are no longer used for new writes.

Key tables and their schemas are defined in app/database/schema.py (SCHEMA_SQL).
"""
import re as _re
from datetime import date, datetime
from typing import Optional
import pandas as pd
from .connection import Database
from .schema import Account, Transaction, Budget


# ── App Settings ──────────────────────────────────────────────────────────────

def get_setting(db: Database, key: str) -> Optional[str]:
    """Return the value for key from app_settings, or None if not set."""
    row = db.fetchone("SELECT value FROM app_settings WHERE key = ?", [key])
    return row[0] if row else None


def save_setting(db: Database, key: str, value: str) -> None:
    """Upsert a key/value pair into app_settings."""
    db.execute("""
        INSERT INTO app_settings (key, value, updated_at)
        VALUES (?, ?, now())
        ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = now()
    """, [key, value])


# ── Institutions / Accounts ───────────────────────────────────────────────────

def delete_account(db: Database, account_id: int) -> None:
    """Hard-delete a single account and all its associated data."""
    db.execute("DELETE FROM file_account_mappings WHERE account_id = ?", [account_id])
    db.execute("DELETE FROM account_promos WHERE account_id = ?", [account_id])
    db.execute("DELETE FROM silver.balance_snapshots WHERE account_id = ?", [account_id])
    db.execute("DELETE FROM silver.transactions WHERE account_id = ?", [account_id])
    db.execute("UPDATE imported_files SET account_id = NULL WHERE account_id = ?", [account_id])
    db.execute("DELETE FROM silver.accounts WHERE id = ?", [account_id])


def delete_institution(db: Database, plaid_item_db_id: int) -> None:
    """Hard-delete an institution and every account/transaction under it."""
    db.execute("""
        DELETE FROM file_account_mappings
        WHERE account_id IN (SELECT id FROM silver.accounts WHERE plaid_item_id = ?)
    """, [plaid_item_db_id])
    db.execute("""
        DELETE FROM account_promos
        WHERE account_id IN (SELECT id FROM silver.accounts WHERE plaid_item_id = ?)
    """, [plaid_item_db_id])
    db.execute("""
        DELETE FROM silver.balance_snapshots
        WHERE account_id IN (SELECT id FROM silver.accounts WHERE plaid_item_id = ?)
    """, [plaid_item_db_id])
    db.execute("""
        DELETE FROM silver.transactions
        WHERE account_id IN (SELECT id FROM silver.accounts WHERE plaid_item_id = ?)
    """, [plaid_item_db_id])
    db.execute("""
        UPDATE imported_files SET account_id = NULL
        WHERE account_id IN (SELECT id FROM silver.accounts WHERE plaid_item_id = ?)
    """, [plaid_item_db_id])
    db.execute("DELETE FROM silver.accounts WHERE plaid_item_id = ?", [plaid_item_db_id])
    db.execute("DELETE FROM plaid_items WHERE id = ?", [plaid_item_db_id])


# ── Accounts ──────────────────────────────────────────────────────────────────

def upsert_account(db: Database, account: Account) -> int:
    """Insert or update an account in silver.accounts. Returns the internal id.

    Note: this writes directly to silver, bypassing bronze. Account writes do
    not follow the bronze-first path because account data is relatively static
    (name, type, balance) and the medallion audit trail for accounts is less
    critical than for transactions.
    """
    db.execute("""
        INSERT INTO silver.accounts (plaid_item_id, plaid_account_id, name, official_name,
                              type, subtype, current_balance, available_balance,
                              currency_code, last_updated)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, now())
        ON CONFLICT (plaid_account_id) DO UPDATE SET
            name = excluded.name,
            current_balance = excluded.current_balance,
            available_balance = excluded.available_balance,
            last_updated = now()
    """, [
        account.plaid_item_id, account.plaid_account_id, account.name,
        account.official_name, account.type, account.subtype,
        account.current_balance, account.available_balance, account.currency_code
    ])
    row = db.fetchone("SELECT id FROM silver.accounts WHERE plaid_account_id = ?", [account.plaid_account_id])
    return row[0]


def get_active_accounts(db: Database) -> pd.DataFrame:
    """Return all active accounts joined to their institution name."""
    return db.df("""
        SELECT a.*, p.institution_name
        FROM silver.accounts a
        JOIN plaid_items p ON a.plaid_item_id = p.id
        WHERE a.is_active = true
        ORDER BY p.institution_name, a.name
    """)


def get_account_id(db: Database, plaid_account_id: str) -> Optional[int]:
    row = db.fetchone("SELECT id FROM silver.accounts WHERE plaid_account_id = ?", [plaid_account_id])
    return row[0] if row else None


# ── Transactions ──────────────────────────────────────────────────────────────

def upsert_transaction(db: Database, txn: Transaction) -> None:
    """Direct silver upsert — kept for legacy/test use. New code should use bronze + pipeline."""
    db.execute("""
        INSERT INTO silver.transactions (plaid_transaction_id, account_id, date, amount, name,
                                  merchant_name, category_primary, category_detailed,
                                  pending, is_transfer, is_income)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (plaid_transaction_id) DO UPDATE SET
            amount = excluded.amount,
            name = excluded.name,
            merchant_name = excluded.merchant_name,
            category_primary = excluded.category_primary,
            category_detailed = excluded.category_detailed,
            pending = excluded.pending,
            is_transfer = excluded.is_transfer,
            is_income = excluded.is_income,
            updated_at = now()
    """, [
        txn.plaid_transaction_id, txn.account_id, txn.date, txn.amount, txn.name,
        txn.merchant_name, txn.category_primary, txn.category_detailed,
        txn.pending, txn.is_transfer, txn.is_income
    ])


def remove_transaction(db: Database, plaid_transaction_id: str) -> None:
    db.execute("DELETE FROM silver.transactions WHERE plaid_transaction_id = ?", [plaid_transaction_id])


def delete_transaction(db: Database, transaction_id: int) -> None:
    """Hard-delete a single transaction by its integer id."""
    db.execute("DELETE FROM silver.transactions WHERE id = ?", [transaction_id])


def set_transaction_one_time(db: Database, transaction_id: int, is_one_time: bool) -> None:
    """Flag/unflag an income transaction (bonus, gift, one-off reimbursement) as
    excluded from the recurring-income average the Cash Flow tab computes."""
    db.execute(
        "UPDATE silver.transactions SET is_one_time = ? WHERE id = ?",
        [is_one_time, transaction_id],
    )


def count_similar_transactions(db: Database, txn_id: int) -> tuple[int, str]:
    """Count other transactions with the same merchant prefix as txn_id.

    Returns (count, merchant_label). Uses the same matching as propagate functions.
    """
    row = db.fetchone(
        "SELECT merchant_name, name FROM silver.transactions WHERE id = ?", [txn_id]
    )
    if not row:
        return 0, ""
    merchant_name, raw_name = row
    if merchant_name:
        count_row = db.fetchone(
            "SELECT COUNT(*) FROM silver.transactions "
            "WHERE LOWER(merchant_name) = LOWER(?) AND id != ?",
            [merchant_name, txn_id],
        )
        return (int(count_row[0]) if count_row else 0), merchant_name
    key = _merchant_key(raw_name or "")
    if len(key) < 3:
        return 0, raw_name or ""
    count_row = db.fetchone(
        "SELECT COUNT(*) FROM silver.transactions "
        "WHERE merchant_name IS NULL AND LOWER(name) LIKE LOWER(?) AND id != ?",
        [key + "%", txn_id],
    )
    return (int(count_row[0]) if count_row else 0), key


def delete_similar_transactions(db: Database, txn_id: int) -> tuple[int, str]:
    """Delete all transactions with the same merchant prefix, except txn_id.

    Returns (number deleted, merchant_label).
    """
    row = db.fetchone(
        "SELECT merchant_name, name FROM silver.transactions WHERE id = ?", [txn_id]
    )
    if not row:
        return 0, ""
    merchant_name, raw_name = row
    if merchant_name:
        count_row = db.fetchone(
            "SELECT COUNT(*) FROM silver.transactions "
            "WHERE LOWER(merchant_name) = LOWER(?) AND id != ?",
            [merchant_name, txn_id],
        )
        count = int(count_row[0]) if count_row else 0
        if count:
            db.execute(
                "DELETE FROM silver.transactions "
                "WHERE LOWER(merchant_name) = LOWER(?) AND id != ?",
                [merchant_name, txn_id],
            )
        return count, merchant_name
    key = _merchant_key(raw_name or "")
    if len(key) < 3:
        return 0, raw_name or ""
    count_row = db.fetchone(
        "SELECT COUNT(*) FROM silver.transactions "
        "WHERE merchant_name IS NULL AND LOWER(name) LIKE LOWER(?) AND id != ?",
        [key + "%", txn_id],
    )
    count = int(count_row[0]) if count_row else 0
    if count:
        db.execute(
            "DELETE FROM silver.transactions "
            "WHERE merchant_name IS NULL AND LOWER(name) LIKE LOWER(?) AND id != ?",
            [key + "%", txn_id],
        )
    return count, key


def _merchant_prefix_sql() -> str:
    """Stable 20-char merchant fingerprint used as the duplicate-detection partition key.

    Steps applied to COALESCE(merchant_name, name):
    1. Lowercase.
    2. Strip common payment-processor prefixes (SQ *, TST*, SP *, etc.) so that
       "SQ *EXAMPLESHOP" and "EXAMPLESHOP PURCHASE 260101" share the same key.
    3. Replace every run of non-letter characters (digits, hyphens, *, #, spaces,
       reference codes, etc.) with a single space — so "EXAMPLESHOP-PURCHASE 260101
       1234567890123 Jane Doe" becomes "exampleshop purchase jane doe".
    4. Trim leading/trailing whitespace.
    5. Take the first 20 characters then trim again — two rows that share the same
       merchant prefix but differ only in trailing reference numbers/customer names
       will produce identical keys.
    """
    return r"""
        TRIM(SUBSTR(
            TRIM(REGEXP_REPLACE(
                REGEXP_REPLACE(
                    LOWER(COALESCE(merchant_name, name)),
                    '^(sq \*|tst\*|sp \*|pp\*|paypal \*|vzwrlss\*)',
                    ''
                ),
                '[^a-z]+',
                ' ',
                'g'
            )),
            1, 20
        ))
    """


def count_duplicate_transactions(db: Database) -> int:
    """Return how many silver rows would be removed by remove_duplicate_transactions."""
    row = db.fetchone("""
        WITH ranked AS (
            SELECT id,
                   ROW_NUMBER() OVER (
                       PARTITION BY account_id, date, ROUND(amount, 2)
                       ORDER BY id
                   ) AS rn
            FROM silver.transactions
        )
        SELECT COUNT(*) FROM ranked WHERE rn > 1
    """)
    return int(row[0]) if row else 0


def remove_duplicate_transactions(db: Database) -> int:
    """Delete duplicate silver rows, keeping the earliest (lowest id) per group.

    Two rows are considered duplicates when they share the same account, date,
    and amount (rounded to cents to avoid float precision mismatches). Before deleting:
      - Merges user_category / notes / flags from duplicates onto the kept row
        so no user edits are lost.
      - Deletes the corresponding bronze rows so TransformPipeline.bronze_to_silver
        cannot re-insert them on the next run.
    Returns the number of rows deleted.
    """
    dups = db.df("""
        WITH ranked AS (
            SELECT id, plaid_transaction_id, user_category, notes,
                   is_transfer, is_income,
                   FIRST_VALUE(id) OVER (
                       PARTITION BY account_id, date, ROUND(amount, 2)
                       ORDER BY id
                   ) AS keep_id,
                   ROW_NUMBER() OVER (
                       PARTITION BY account_id, date, ROUND(amount, 2)
                       ORDER BY id
                   ) AS rn
            FROM silver.transactions
        )
        SELECT id, plaid_transaction_id, keep_id, user_category, notes,
               is_transfer, is_income
        FROM ranked WHERE rn > 1
    """)

    if dups.empty:
        return 0

    # Merge user data from duplicates onto the row that will be kept
    import pandas as _pd
    for _, dup in dups.iterrows():
        user_cat = None if _pd.isna(dup["user_category"]) else dup["user_category"]
        notes_val = None if _pd.isna(dup["notes"]) else dup["notes"]
        if user_cat or notes_val:
            db.execute("""
                UPDATE silver.transactions SET
                    user_category = COALESCE(user_category, ?),
                    notes         = COALESCE(notes, ?),
                    is_transfer   = is_transfer OR ?,
                    is_income     = is_income   OR ?,
                    updated_at    = now()
                WHERE id = ?
            """, [
                user_cat, notes_val,
                bool(dup["is_transfer"]), bool(dup["is_income"]),
                int(dup["keep_id"]),
            ])

    # Remove the duplicate bronze rows so the pipeline cannot re-insert them
    dup_txn_ids = dups["plaid_transaction_id"].tolist()
    placeholders = ",".join("?" * len(dup_txn_ids))
    db.execute(
        f"DELETE FROM bronze.raw_transactions WHERE source_id IN ({placeholders})",
        dup_txn_ids,
    )

    # Remove the duplicate silver rows
    dup_ids = [int(i) for i in dups["id"].tolist()]
    placeholders = ",".join("?" * len(dup_ids))
    db.execute(
        f"DELETE FROM silver.transactions WHERE id IN ({placeholders})",
        dup_ids,
    )

    return len(dup_ids)


def get_transactions(
    db: Database,
    start: date,
    end: date,
    account_id: Optional[int] = None,
    category: Optional[str] = None,
    search: Optional[str] = None
) -> pd.DataFrame:
    """Return transactions matching the given filters with a running balance for credit accounts.

    The running balance CTE computes a cumulative sum over ALL credit transactions
    (no date filter) so the balance shown for any visible row reflects the true
    account balance at that point in time, even when the date range is restricted.
    """
    # The running CTE covers ALL credit transactions (no date filter) so the
    # balance at each visible row is accurate regardless of the date filter.
    sql = """
        WITH all_credit AS (
            SELECT t.id, t.account_id, t.date,
                   CASE WHEN t.is_income THEN -t.amount ELSE t.amount END AS signed_change
            FROM silver.transactions t
            JOIN silver.accounts a ON t.account_id = a.id
            WHERE a.type = 'credit'
        ),
        running AS (
            SELECT id,
                   COALESCE(SUM(signed_change) OVER (
                       PARTITION BY account_id
                       ORDER BY date DESC, id DESC
                       ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
                   ), 0) AS future_sum
            FROM all_credit
        )
        SELECT t.*,
               a.name AS account_name,
               a.current_balance AS account_balance,
               a.type AS account_type,
               CASE WHEN a.type = 'credit' THEN
                   a.current_balance - r.future_sum
               ELSE NULL END AS running_balance
        FROM silver.transactions t
        JOIN silver.accounts a ON t.account_id = a.id
        LEFT JOIN running r ON t.id = r.id
        WHERE t.date BETWEEN ? AND ?
    """
    params: list = [start, end]
    if account_id:
        sql += " AND t.account_id = ?"
        params.append(account_id)
    if category:
        sql += " AND COALESCE(t.user_category, t.category_primary) = ?"
        params.append(category)
    if search:
        sql += " AND (t.name ILIKE ? OR t.merchant_name ILIKE ?)"
        params += [f"%{search}%", f"%{search}%"]
    sql += " ORDER BY t.date DESC"
    return db.df(sql, params)


def get_used_categories(db: Database) -> list[str]:
    """Return distinct user-assigned categories ordered by frequency of use."""
    df = db.df("""
        SELECT user_category, COUNT(*) AS cnt
        FROM silver.transactions
        WHERE user_category IS NOT NULL AND user_category != ''
        GROUP BY user_category
        ORDER BY cnt DESC
    """)
    return df["user_category"].tolist() if not df.empty else []


def update_transaction_category(db: Database, transaction_id: int, category: str) -> None:
    """Set user_category on a transaction. This overrides category_primary in all reports."""
    db.execute("""
        UPDATE silver.transactions SET user_category = ?, updated_at = now()
        WHERE id = ?
    """, [category, transaction_id])


def _merchant_key(name: str) -> str:
    """Extract the stable prefix from a raw transaction description.

    Strips payment-processor codes (SQ *, TST*, etc.) then returns everything
    before the first digit, asterisk, or # — so "STARBUCKS #1234" → "STARBUCKS"
    and "SQ *BLUE BOTTLE COFFEE" → "BLUE BOTTLE COFFEE".
    """
    name = _re.sub(
        r'^(SQ \*|TST\*|SP \*|PP\*|PAYPAL \*|VZWRLSS\*)',
        '', name.strip(), flags=_re.IGNORECASE,
    )
    m = _re.match(r"^([A-Za-z &'\-\.]+)", name.strip())
    if m:
        key = m.group(1).strip().rstrip(" &-")
        if len(key) >= 3:
            return key
    return name.strip()


def count_propagatable_by_merchant(db: Database, txn_id: int) -> tuple[int, str]:
    """Return (count, merchant_label) of uncategorised same-merchant transactions.

    Mirrors the matching logic in propagate_category_by_merchant without writing anything.
    """
    row = db.fetchone(
        "SELECT merchant_name, name FROM silver.transactions WHERE id = ?", [txn_id]
    )
    if not row:
        return 0, ""
    merchant_name, raw_name = row
    if merchant_name:
        count_row = db.fetchone(
            "SELECT COUNT(*) FROM silver.transactions "
            "WHERE LOWER(merchant_name) = LOWER(?) AND user_category IS NULL AND id != ?",
            [merchant_name, txn_id],
        )
        return (int(count_row[0]) if count_row else 0), merchant_name
    key = _merchant_key(raw_name or "")
    if len(key) < 3:
        return 0, raw_name or ""
    count_row = db.fetchone(
        "SELECT COUNT(*) FROM silver.transactions "
        "WHERE merchant_name IS NULL AND LOWER(name) LIKE LOWER(?) "
        "AND user_category IS NULL AND id != ?",
        [key + "%", txn_id],
    )
    return (int(count_row[0]) if count_row else 0), key


def propagate_category_by_merchant(
    db: Database, txn_id: int, category: str
) -> tuple[int, str]:
    """Apply category to all same-merchant transactions that have no user_category.

    Uses exact merchant_name match when available (Chase/structured imports);
    falls back to a normalised name-prefix LIKE match for OFX/raw descriptions.
    Skips transactions that already have a user_category so explicit choices
    are never overwritten.

    Returns (number of additional transactions updated, merchant display name).
    """
    row = db.fetchone(
        "SELECT merchant_name, name FROM silver.transactions WHERE id = ?", [txn_id]
    )
    if not row:
        return 0, ""

    merchant_name, raw_name = row

    if merchant_name:
        count_row = db.fetchone(
            "SELECT COUNT(*) FROM silver.transactions "
            "WHERE LOWER(merchant_name) = LOWER(?) AND user_category IS NULL AND id != ?",
            [merchant_name, txn_id],
        )
        count = int(count_row[0]) if count_row else 0
        if count:
            db.execute(
                "UPDATE silver.transactions SET user_category = ?, updated_at = now() "
                "WHERE LOWER(merchant_name) = LOWER(?) AND user_category IS NULL AND id != ?",
                [category, merchant_name, txn_id],
            )
        return count, merchant_name

    key = _merchant_key(raw_name or "")
    if len(key) < 3:
        return 0, raw_name or ""

    count_row = db.fetchone(
        "SELECT COUNT(*) FROM silver.transactions "
        "WHERE merchant_name IS NULL AND LOWER(name) LIKE LOWER(?) "
        "AND user_category IS NULL AND id != ?",
        [key + "%", txn_id],
    )
    count = int(count_row[0]) if count_row else 0
    if count:
        db.execute(
            "UPDATE silver.transactions SET user_category = ?, updated_at = now() "
            "WHERE merchant_name IS NULL AND LOWER(name) LIKE LOWER(?) "
            "AND user_category IS NULL AND id != ?",
            [category, key + "%", txn_id],
        )
    return count, key


def propagate_transfer_by_name(db: Database, txn_id: int) -> tuple[int, str]:
    """Mark all transactions with a similar name as transfers.

    Uses the same 20-char normalised merchant key as the dedup logic so that
    names differing only in embedded dates or reference numbers (e.g. "Save As
    You Go Transfer Debit 260101 to Xxxxxxxxxxx7405") are treated as the same
    merchant and all marked as transfers together.

    Returns (count of additional rows updated, display name).
    Only updates rows that are not already marked as transfers.
    """
    prefix_sql = _merchant_prefix_sql()
    row = db.fetchone(
        f"SELECT name, ({prefix_sql}) AS prefix FROM silver.transactions WHERE id = ?",
        [txn_id],
    )
    if not row:
        return 0, ""
    name, prefix = row[0], row[1]
    if not prefix:
        return 0, name

    count_row = db.fetchone(
        f"SELECT COUNT(*) FROM silver.transactions "
        f"WHERE ({prefix_sql}) = ? AND NOT is_transfer AND id != ?",
        [prefix, txn_id],
    )
    count = int(count_row[0]) if count_row else 0
    if count:
        db.execute(
            f"UPDATE silver.transactions SET is_transfer = TRUE, updated_at = now() "
            f"WHERE ({prefix_sql}) = ? AND NOT is_transfer AND id != ?",
            [prefix, txn_id],
        )
    return count, name


def update_transaction_flags(
    db: Database,
    transaction_id: int,
    is_transfer: Optional[bool] = None,
    is_income: Optional[bool] = None,
    notes: Optional[str] = None
) -> None:
    parts, params = [], []
    if is_transfer is not None:
        parts.append("is_transfer = ?"); params.append(is_transfer)
    if is_income is not None:
        parts.append("is_income = ?"); params.append(is_income)
    if notes is not None:
        parts.append("notes = ?"); params.append(notes)
    if not parts:
        return
    params.append(transaction_id)
    db.execute(f"UPDATE silver.transactions SET {', '.join(parts)} WHERE id = ?", params)


# ── Budgets ───────────────────────────────────────────────────────────────────

def upsert_budget(db: Database, budget: Budget) -> None:
    db.execute("""
        INSERT INTO budgets (name, category, month, amount, rollover)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (category, month) DO UPDATE SET
            name = excluded.name,
            amount = excluded.amount,
            rollover = excluded.rollover
    """, [budget.name, budget.category, budget.month, budget.amount, budget.rollover])


def delete_budget(db: Database, budget_id: int) -> None:
    db.execute("DELETE FROM budgets WHERE id = ?", [budget_id])


def get_budgets_for_month(db: Database, month: date) -> pd.DataFrame:
    first = month.replace(day=1)
    return db.df("SELECT * FROM budgets WHERE month = ? ORDER BY category", [first])


def copy_budgets_to_month(db: Database, source_month: date, target_month: date) -> None:
    src = source_month.replace(day=1)
    tgt = target_month.replace(day=1)
    db.execute("""
        INSERT INTO budgets (name, category, month, amount, rollover)
        SELECT name, category, ?, amount, rollover FROM budgets WHERE month = ?
        ON CONFLICT (category, month) DO NOTHING
    """, [tgt, src])


# ── Debt Payoff ───────────────────────────────────────────────────────────────

def get_debt_accounts(db: Database) -> pd.DataFrame:
    return db.df("""
        SELECT a.id, a.name, a.type, a.subtype,
               ABS(COALESCE(a.current_balance, 0)) AS balance,
               a.interest_rate,
               a.min_payment,
               p.institution_name
        FROM silver.accounts a
        JOIN plaid_items p ON a.plaid_item_id = p.id
        WHERE a.is_active = true
          AND (a.type IN ('credit', 'loan')
               OR (a.type = 'manual' AND (a.interest_rate > 0 OR a.min_payment > 0)))
          AND ABS(COALESCE(a.current_balance, 0)) > 0
        ORDER BY p.institution_name, a.name
    """)


def update_account_debt_info(db: Database, account_id: int,
                              interest_rate: float, min_payment: float) -> None:
    db.execute("""
        UPDATE silver.accounts SET interest_rate = ?, min_payment = ? WHERE id = ?
    """, [interest_rate, min_payment, account_id])


def save_account_promos(db: Database, account_id: int, promos: list) -> None:
    """Replace all promotional balances for an account."""
    db.execute("DELETE FROM account_promos WHERE account_id = ?", [account_id])
    for p in promos:
        db.execute("""
            INSERT INTO account_promos
                (account_id, promo_balance, promo_apr, promo_end_date, is_deferred_interest, description)
            VALUES (?, ?, 0.0, ?, ?, ?)
        """, [account_id, p.promo_balance, p.promo_end_date, p.is_deferred_interest, p.description])


def get_account_promos(db: Database, account_id: int) -> pd.DataFrame:
    return db.df("""
        SELECT * FROM account_promos WHERE account_id = ?
        ORDER BY promo_end_date NULLS LAST
    """, [account_id])


# ── File → Account Learned Mappings ──────────────────────────────────────────

def save_file_account_mapping(db: Database, filename_key: str, account_id: int) -> None:
    if not filename_key:
        return
    db.execute("""
        INSERT INTO file_account_mappings (filename_key, account_id)
        VALUES (?, ?)
        ON CONFLICT (filename_key) DO UPDATE SET account_id = excluded.account_id
    """, [filename_key, account_id])


def get_file_account_mapping(db: Database, filename_key: str) -> Optional[int]:
    row = db.fetchone(
        "SELECT account_id FROM file_account_mappings WHERE filename_key = ?",
        [filename_key],
    )
    return row[0] if row else None


# ── Imported Files ────────────────────────────────────────────────────────────

def is_file_imported(db: Database, filepath: str) -> bool:
    row = db.fetchone("SELECT id FROM imported_files WHERE filepath = ?", [filepath])
    return row is not None


def record_imported_file(
    db: Database, filepath: str, account_id: Optional[int],
    txn_count: int, status: str = "imported"
) -> None:
    from pathlib import Path
    db.execute("""
        INSERT INTO imported_files (filepath, filename, account_id, txn_count, status)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (filepath) DO UPDATE SET
            account_id = excluded.account_id,
            txn_count  = excluded.txn_count,
            status     = excluded.status,
            imported_at = now()
    """, [filepath, Path(filepath).name, account_id, txn_count, status])


def get_pending_import_files(db: Database) -> list[str]:
    df = db.df("SELECT filepath FROM imported_files WHERE status = 'pending' ORDER BY imported_at")
    return df["filepath"].tolist()


def reset_imported_file_statuses(db: Database) -> int:
    """Delete 'imported' records so AutoImporter re-processes them on next scan.
    Leaves 'pending', 'error', and 'skipped' records untouched — skipped
    represents a deliberate user decision and must not be auto-cleared."""
    df = db.df("SELECT COUNT(*) AS n FROM imported_files WHERE status = 'imported'")
    count = int(df.iloc[0]["n"])
    db.execute("DELETE FROM imported_files WHERE status = 'imported'")
    return count


def reset_account_file_statuses(db: Database, account_id: int) -> int:
    """Delete 'imported' records for one account so its files are re-processed."""
    df = db.df(
        "SELECT COUNT(*) AS n FROM imported_files WHERE account_id = ? AND status = 'imported'",
        [account_id],
    )
    count = int(df.iloc[0]["n"])
    db.execute(
        "DELETE FROM imported_files WHERE account_id = ? AND status = 'imported'",
        [account_id],
    )
    return count


# ── Manual institution / account creation ────────────────────────────────────

def ensure_manual_item(db: Database) -> int:
    """Return the id of the shared '__manual__' institution, creating it if absent.

    Lifted from ImportDialog._ensure_manual_item so headless ingestion can create
    accounts without the PyQt UI. plaid_items is just the institution grouper.
    """
    row = db.fetchone("SELECT id FROM plaid_items WHERE item_id = '__manual__'")
    if row:
        return row[0]
    db.execute(
        "INSERT INTO plaid_items "
        "(item_id, institution_id, institution_name, access_token_enc) "
        "VALUES ('__manual__', '__manual__', 'Manual Import', CAST('' AS BLOB))"
    )
    row = db.fetchone("SELECT id FROM plaid_items WHERE item_id = '__manual__'")
    return row[0]


def ensure_institution(db: Database, institution_name: Optional[str]) -> int:
    """Return the plaid_items id for institution_name, creating it if absent.

    Used by headless ingestion so auto-created accounts group under a readable
    institution (e.g. 'Chase') instead of all landing under 'Manual Import'.
    """
    name = (institution_name or "Manual Import").strip() or "Manual Import"
    slug = "inst_" + _re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    row = db.fetchone("SELECT id FROM plaid_items WHERE item_id = ?", [slug])
    if row:
        return row[0]
    db.execute(
        "INSERT INTO plaid_items "
        "(item_id, institution_id, institution_name, access_token_enc) "
        "VALUES (?, ?, ?, CAST('' AS BLOB))",
        [slug, slug, name],
    )
    row = db.fetchone("SELECT id FROM plaid_items WHERE item_id = ?", [slug])
    return row[0]


# ── Payment matches (checking outflow ↔ card payment credit) ──────────────────

def clear_payment_matches(db: Database) -> None:
    """Remove all stored matches (the matcher rebuilds them from scratch each run)."""
    db.execute("DELETE FROM payment_matches")


def save_payment_matches(db: Database, matches: list[dict]) -> None:
    """Insert matched pairs. Each dict: checking_txn_id, card_txn_id, amount,
    matched_on, confidence. Duplicate pairs are ignored."""
    for m in matches:
        db.execute("""
            INSERT INTO payment_matches
                (checking_txn_id, card_txn_id, amount, matched_on, confidence)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (checking_txn_id, card_txn_id) DO NOTHING
        """, [
            int(m["checking_txn_id"]), int(m["card_txn_id"]),
            float(m["amount"]), m.get("matched_on"), float(m.get("confidence", 1.0)),
        ])


def get_payment_matches(db: Database) -> pd.DataFrame:
    """Return matched payment pairs with both sides' account names and dates."""
    return db.df("""
        SELECT pm.id, pm.amount, pm.matched_on, pm.confidence,
               ck.date AS checking_date, ck.name AS checking_name,
               cka.name AS checking_account,
               cd.date AS card_date, cd.name AS card_name,
               cda.name AS card_account
        FROM payment_matches pm
        JOIN silver.transactions ck  ON pm.checking_txn_id = ck.id
        JOIN silver.accounts     cka ON ck.account_id = cka.id
        JOIN silver.transactions cd  ON pm.card_txn_id = cd.id
        JOIN silver.accounts     cda ON cd.account_id = cda.id
        ORDER BY pm.matched_on DESC
    """)


# ── Balance Snapshots ─────────────────────────────────────────────────────────

def upsert_balance_snapshot(db: Database, account_id: int, snap_date: date, balance: float) -> None:
    db.execute("""
        INSERT INTO silver.balance_snapshots (account_id, date, balance)
        VALUES (?, ?, ?)
        ON CONFLICT (account_id, date) DO UPDATE SET balance = excluded.balance
    """, [account_id, snap_date, balance])


# ── Cash Flow Items (simplified income/expense view) ───────────────────────────

def get_cash_flow_items(db: Database) -> pd.DataFrame:
    return db.df("""
        SELECT id, section, label, monthly_amount, is_estimate, notes, sort_order
        FROM cash_flow_items
        ORDER BY section, sort_order, id
    """)


def add_cash_flow_item(
    db: Database, section: str, label: str, monthly_amount: float,
    is_estimate: bool = False, notes: Optional[str] = None, sort_order: int = 0,
) -> int:
    db.execute("""
        INSERT INTO cash_flow_items (section, label, monthly_amount, is_estimate, notes, sort_order)
        VALUES (?, ?, ?, ?, ?, ?)
    """, [section, label, monthly_amount, is_estimate, notes, sort_order])
    return db.fetchone("SELECT MAX(id) FROM cash_flow_items")[0]


def update_cash_flow_item(
    db: Database, item_id: int, label: str, monthly_amount: float,
    is_estimate: bool, notes: Optional[str] = None,
) -> None:
    db.execute("""
        UPDATE cash_flow_items
        SET label = ?, monthly_amount = ?, is_estimate = ?, notes = ?, updated_at = now()
        WHERE id = ?
    """, [label, monthly_amount, is_estimate, notes, item_id])


def delete_cash_flow_item(db: Database, item_id: int) -> None:
    db.execute("DELETE FROM cash_flow_items WHERE id = ?", [item_id])
