# Database Schema

The app uses a single DuckDB file at `data/budget.duckdb` (demo: `data/demo.duckdb`).

## Entity Relationship Diagram

```
plaid_items  (institution grouper — one row per institution)
    │
    │ 1:N
    ▼
silver.accounts ───────────────────────┐
    │                                  │
    │ 1:N                              │ 1:N
    ▼                                  ▼
silver.transactions          silver.balance_snapshots

budgets (standalone, joined by category name)

app_settings (key/value store)
```

## Tables

### `plaid_items`
One row per institution. Used as a grouper for accounts in the UI tree.

> Note: The table retains its original name for schema compatibility with existing databases.
> The `access_token_enc` column is vestigial and unused.

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER PK | Auto-generated via sequence |
| `item_id` | VARCHAR UNIQUE | Stable identifier (e.g., `__manual__` for manual imports) |
| `institution_id` | VARCHAR | Institution identifier |
| `institution_name` | VARCHAR | Display name (e.g., "Chase", "Manual Import") |
| `is_active` | BOOLEAN | False when institution is removed |

### `silver.accounts`
One row per bank account.

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER PK | |
| `plaid_item_id` | INTEGER FK | → `plaid_items.id` |
| `plaid_account_id` | VARCHAR UNIQUE | Stable account identifier (e.g., `manual_chase_checking`) |
| `name` | VARCHAR | Display name (e.g., "Total Checking") |
| `type` | VARCHAR | `depository`, `credit`, `loan`, `manual` |
| `subtype` | VARCHAR | `checking`, `savings`, `credit card`, etc. |
| `current_balance` | DOUBLE | Latest known balance |
| `available_balance` | DOUBLE | Available balance (may differ for credit) |
| `currency_code` | VARCHAR | Default `USD` |
| `last_updated` | TIMESTAMP | When balance was last refreshed |
| `interest_rate` | DOUBLE | APR as decimal (e.g., 0.2774 for 27.74%) |
| `min_payment` | DOUBLE | Minimum payment amount |
| `balance_as_of` | DATE | Date of the most recent statement balance was captured from |

### `silver.transactions`
One row per transaction across all accounts.

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER PK | |
| `plaid_transaction_id` | VARCHAR UNIQUE | Source transaction ID (from OFX, CSV, or PDF parser) |
| `account_id` | INTEGER FK | → `silver.accounts.id` |
| `date` | DATE | Transaction date |
| `amount` | DOUBLE | **Always positive** |
| `name` | VARCHAR | Transaction description from bank |
| `merchant_name` | VARCHAR | Cleaned merchant name |
| `category_primary` | VARCHAR | Primary category (e.g., `FOOD_AND_DRINK`) |
| `category_detailed` | VARCHAR | Detailed category |
| `user_category` | VARCHAR | User override — takes precedence in all analysis |
| `pending` | BOOLEAN | True for unsettled transactions |
| `is_transfer` | BOOLEAN | Excluded from expense totals |
| `is_income` | BOOLEAN | Income transactions |
| `notes` | VARCHAR | User-added note |

**Category resolution:** All analysis queries use `COALESCE(user_category, category_primary, 'Other')` so user overrides always win.

### `budgets`
Monthly spending targets per category.

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER PK | |
| `name` | VARCHAR | Display name for the budget line |
| `category` | VARCHAR | Matches `user_category` / `category_primary` |
| `month` | DATE | Always stored as the 1st of the month |
| `amount` | DOUBLE | Monthly budget target |
| `rollover` | BOOLEAN | Reserved for future rollover support |
| UNIQUE | `(category, month)` | One budget per category per month |

### `silver.balance_snapshots`
Daily balance history for net worth tracking.

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER PK | |
| `account_id` | INTEGER FK | → `silver.accounts.id` |
| `date` | DATE | Snapshot date |
| `balance` | DOUBLE | Account balance on that date |
| UNIQUE | `(account_id, date)` | One snapshot per account per day |

### `account_promos`
Promotional balance details for credit cards (0% APR periods, deferred interest).

| Column | Type | Description |
|--------|------|-------------|
| `account_id` | INTEGER FK | → `silver.accounts.id` |
| `promo_balance` | DOUBLE | Balance under the promotional rate |
| `promo_apr` | DOUBLE | Promotional APR (always 0.0 for 0% promos) |
| `promo_end_date` | DATE | When the promotion expires |
| `is_deferred_interest` | BOOLEAN | True for deferred interest (avoid!) |

### `bronze.raw_transactions`
Append-only ingestion layer. Every transaction ever ingested is stored here as raw JSON.

| Column | Type | Description |
|--------|------|-------------|
| `source` | VARCHAR | `csv`, `ofx`, `pdf` |
| `source_id` | VARCHAR | Source transaction ID |
| `raw_json` | VARCHAR | Full payload serialised as JSON |
| `account_ref` | VARCHAR | Internal account_id (str) |
| UNIQUE | `(source, source_id)` | Prevents duplicate ingestion |

### `app_settings`
Simple key/value configuration store.

| Key | Description |
|-----|-------------|
| `last_sync_at` | ISO timestamp of last statement rescan |
| `app_version` | Version string at last launch |

### `imported_files`
Tracks which statement files have been processed.

| Column | Type | Description |
|--------|------|-------------|
| `filepath` | VARCHAR UNIQUE | Absolute path to the file |
| `account_id` | INTEGER | Account the file was assigned to |
| `status` | VARCHAR | `imported`, `pending`, `skipped`, `error` |

### `file_account_mappings`
Learned filename → account assignments so repeated imports don't need user confirmation.

| Column | Type | Description |
|--------|------|-------------|
| `filename_key` | VARCHAR UNIQUE | Normalised filename stem (dates stripped) |
| `account_id` | INTEGER | Account to assign this file pattern to |

## DuckDB vs SQLite — Why It Matters Here

The analysis engine runs queries like:

```sql
-- Monthly rollup — fast in DuckDB's columnar engine
SELECT DATE_TRUNC('month', date) AS month,
       SUM(amount) FILTER (WHERE is_income)                          AS income,
       SUM(amount) FILTER (WHERE NOT is_income AND NOT is_transfer)  AS expenses
FROM silver.transactions
GROUP BY 1
ORDER BY 1
```

DuckDB executes these aggregations column-by-column in vectorized batches. On a table with 50,000 transactions, DuckDB is typically 10–50× faster than SQLite for this type of query.

Direct pandas integration means no conversion step:
```python
df = db.df("SELECT ...")  # returns pd.DataFrame immediately
```
