"""
Database schema definitions for the Budget Planner.

SCHEMA_SQL is a single SQL string executed on every database open. Every
statement uses IF NOT EXISTS so it is safe to re-run against an existing database
— it creates what's missing and leaves everything else alone.

Medallion architecture within a single DuckDB file:
  main schema  — application tables (plaid_items, budgets, app_settings, etc.)
  bronze schema — append-only raw ingestion layer; never modified after insert
  silver schema — cleaned, deduplicated canonical tables; upsert-safe
  gold schema   — pre-computed aggregates; full DELETE+INSERT on every pipeline run

Sign conventions:
  - All transaction amounts are stored as positive numbers.
  - is_income=True means the amount was money coming in (paycheck, refund).
  - is_transfer=True means the row is an inter-account move (excluded from expense totals).
  - Credit/loan account balances are stored as negative numbers in balance_snapshots
    so that SUM(balance) across all accounts equals net worth directly.

Note: The plaid_items table retains its original name for schema compatibility with
existing databases. It now serves solely as the institution grouper for manually-
imported accounts. The access_token_enc column is unused but preserved so existing
databases do not require a migration.

The dataclasses below (Account, Transaction, Budget) are lightweight value objects
used to pass data between the query functions and the rest of the application.
They do not enforce constraints — constraints live in the SQL schema.
"""
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

SCHEMA_SQL = """
CREATE SEQUENCE IF NOT EXISTS seq_plaid_items;
CREATE SEQUENCE IF NOT EXISTS seq_accounts;
CREATE SEQUENCE IF NOT EXISTS seq_transactions;
CREATE SEQUENCE IF NOT EXISTS seq_budgets;
CREATE SEQUENCE IF NOT EXISTS seq_balance_snapshots;
CREATE SEQUENCE IF NOT EXISTS seq_imported_files;
CREATE SEQUENCE IF NOT EXISTS seq_account_promos;
CREATE SEQUENCE IF NOT EXISTS seq_file_account_mappings;
CREATE SEQUENCE IF NOT EXISTS seq_payment_matches;

CREATE TABLE IF NOT EXISTS plaid_items (
    id              INTEGER DEFAULT nextval('seq_plaid_items') PRIMARY KEY,
    item_id         VARCHAR UNIQUE NOT NULL,
    institution_id  VARCHAR NOT NULL,
    institution_name VARCHAR NOT NULL,
    access_token_enc BLOB NOT NULL,
    cursor          VARCHAR,
    last_synced_at  TIMESTAMP,
    created_at      TIMESTAMP DEFAULT now(),
    is_active       BOOLEAN DEFAULT true
);

CREATE TABLE IF NOT EXISTS accounts (
    id                  INTEGER DEFAULT nextval('seq_accounts') PRIMARY KEY,
    plaid_item_id       INTEGER NOT NULL REFERENCES plaid_items(id),
    plaid_account_id    VARCHAR UNIQUE NOT NULL,
    name                VARCHAR NOT NULL,
    official_name       VARCHAR,
    type                VARCHAR NOT NULL,
    subtype             VARCHAR,
    current_balance     DOUBLE,
    available_balance   DOUBLE,
    currency_code       VARCHAR DEFAULT 'USD',
    last_updated        TIMESTAMP,
    is_active           BOOLEAN DEFAULT true,
    interest_rate       DOUBLE,
    min_payment         DOUBLE
);

CREATE TABLE IF NOT EXISTS transactions (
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
);

CREATE TABLE IF NOT EXISTS budgets (
    id          INTEGER DEFAULT nextval('seq_budgets') PRIMARY KEY,
    name        VARCHAR NOT NULL,
    category    VARCHAR NOT NULL,
    month       DATE NOT NULL,
    amount      DOUBLE NOT NULL,
    rollover    BOOLEAN DEFAULT false,
    created_at  TIMESTAMP DEFAULT now(),
    UNIQUE(category, month)
);

CREATE TABLE IF NOT EXISTS balance_snapshots (
    id          INTEGER DEFAULT nextval('seq_balance_snapshots') PRIMARY KEY,
    account_id  INTEGER NOT NULL,
    date        DATE NOT NULL,
    balance     DOUBLE NOT NULL,
    UNIQUE(account_id, date)
);

CREATE TABLE IF NOT EXISTS imported_files (
    id          INTEGER DEFAULT nextval('seq_imported_files') PRIMARY KEY,
    filepath    VARCHAR UNIQUE NOT NULL,
    filename    VARCHAR NOT NULL,
    account_id  INTEGER,
    imported_at TIMESTAMP DEFAULT now(),
    txn_count   INTEGER DEFAULT 0,
    status      VARCHAR DEFAULT 'imported'
);

CREATE TABLE IF NOT EXISTS account_promos (
    id                   INTEGER DEFAULT nextval('seq_account_promos') PRIMARY KEY,
    account_id           INTEGER NOT NULL,
    promo_balance        DOUBLE NOT NULL,
    promo_apr            DOUBLE NOT NULL DEFAULT 0.0,
    promo_end_date       DATE,
    is_deferred_interest BOOLEAN NOT NULL DEFAULT false,
    description          VARCHAR
);

-- Maps a normalised filename stem (date stripped) → account_id so that
-- future files with the same pattern are auto-assigned without user input.
CREATE TABLE IF NOT EXISTS file_account_mappings (
    id           INTEGER DEFAULT nextval('seq_file_account_mappings') PRIMARY KEY,
    filename_key VARCHAR UNIQUE NOT NULL,
    account_id   INTEGER NOT NULL,
    created_at   TIMESTAMP DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app_settings (
    key         VARCHAR PRIMARY KEY,
    value       VARCHAR,
    updated_at  TIMESTAMP DEFAULT now()
);

-- Cross-account reconciliation: links a checking-account outflow (the payment you
-- made) to the matching payment credit on a credit-card account. One row per matched
-- pair; a checking txn or card txn appears at most once (enforced by the matcher).
CREATE TABLE IF NOT EXISTS payment_matches (
    id              INTEGER DEFAULT nextval('seq_payment_matches') PRIMARY KEY,
    checking_txn_id INTEGER NOT NULL,
    card_txn_id     INTEGER NOT NULL,
    amount          DOUBLE NOT NULL,
    matched_on      DATE,                 -- checking-side transaction date
    confidence      DOUBLE NOT NULL DEFAULT 1.0,
    created_at      TIMESTAMP DEFAULT now(),
    UNIQUE (checking_txn_id, card_txn_id)
);

CREATE SEQUENCE IF NOT EXISTS seq_cash_flow_items;
CREATE SEQUENCE IF NOT EXISTS seq_cash_flow_dismissed;

-- User-maintained line items for the simplified Cash Flow tab. Deliberately
-- separate from silver.transactions: some lines (a food budget,
-- a planned car payment) are estimates/plans with no corresponding real
-- transaction, so this can't be derived from transaction data alone.
CREATE TABLE IF NOT EXISTS cash_flow_items (
    id             INTEGER DEFAULT nextval('seq_cash_flow_items') PRIMARY KEY,
    section        VARCHAR NOT NULL,   -- 'income' | 'fixed' | 'discretionary'
    label          VARCHAR NOT NULL,
    monthly_amount DOUBLE NOT NULL,
    is_estimate    BOOLEAN DEFAULT false,  -- true = not confirmed against real statements
    notes          VARCHAR,
    sort_order     INTEGER DEFAULT 0,
    created_at     TIMESTAMP DEFAULT now(),
    updated_at     TIMESTAMP DEFAULT now()
);

-- Merchants (or a specific amount-cluster within a merchant) the user has dismissed
-- from the auto-detected recurring list on the Cash Flow tab - a one-time purchase
-- that happened to cluster like a recurring charge, or one of two same-named
-- merchants (e.g. two payroll-deducted contributions that normalize to the same
-- name once account digits are stripped) where only one should still count.
-- amount = NULL dismisses every cluster for that merchant; a specific amount
-- dismisses only the cluster whose average is within recurring.py's tolerance of it.
CREATE TABLE IF NOT EXISTS cash_flow_dismissed_merchants (
    id           INTEGER DEFAULT nextval('seq_cash_flow_dismissed') PRIMARY KEY,
    merchant     VARCHAR NOT NULL,
    amount       DOUBLE,
    dismissed_at TIMESTAMP DEFAULT now(),
    UNIQUE (merchant, amount)
);

-- ── Medallion schemas ─────────────────────────────────────────────────────────

CREATE SCHEMA IF NOT EXISTS bronze;
CREATE SCHEMA IF NOT EXISTS silver;
CREATE SCHEMA IF NOT EXISTS gold;

CREATE SEQUENCE IF NOT EXISTS seq_bronze_raw_transactions;
CREATE SEQUENCE IF NOT EXISTS seq_bronze_raw_accounts;
CREATE SEQUENCE IF NOT EXISTS seq_bronze_raw_file_ingests;
CREATE SEQUENCE IF NOT EXISTS seq_silver_accounts;
CREATE SEQUENCE IF NOT EXISTS seq_silver_transactions;
CREATE SEQUENCE IF NOT EXISTS seq_silver_balance_snapshots;

CREATE TABLE IF NOT EXISTS bronze.raw_transactions (
    id          INTEGER DEFAULT nextval('seq_bronze_raw_transactions') PRIMARY KEY,
    source      VARCHAR NOT NULL,       -- 'csv' | 'ofx' | 'pdf' | 'backfill'
    source_id   VARCHAR NOT NULL,       -- transaction source ID
    raw_json    VARCHAR NOT NULL,       -- full payload serialised as JSON string
    account_ref VARCHAR NOT NULL,       -- integer account_id cast to string
    ingested_at TIMESTAMP DEFAULT now(),
    UNIQUE (source, source_id)
);

CREATE TABLE IF NOT EXISTS bronze.raw_accounts (
    id          INTEGER DEFAULT nextval('seq_bronze_raw_accounts') PRIMARY KEY,
    source      VARCHAR NOT NULL,
    account_id  VARCHAR NOT NULL,
    raw_json    VARCHAR NOT NULL,
    ingested_at TIMESTAMP DEFAULT now()
);

CREATE TABLE IF NOT EXISTS bronze.raw_file_ingests (
    id            INTEGER DEFAULT nextval('seq_bronze_raw_file_ingests') PRIMARY KEY,
    filepath      VARCHAR NOT NULL,
    filename      VARCHAR NOT NULL,
    source_format VARCHAR NOT NULL,    -- 'csv' | 'ofx' | 'qfx' | 'pdf'
    row_count     INTEGER DEFAULT 0,
    ingested_at   TIMESTAMP DEFAULT now(),
    status        VARCHAR DEFAULT 'pending'
);

-- Silver: cleaned, deduplicated, enriched — identical structure to root originals.
-- No FK constraints; integrity enforced by the pipeline, not the DB.

CREATE TABLE IF NOT EXISTS silver.transactions (
    id                      INTEGER DEFAULT nextval('seq_silver_transactions') PRIMARY KEY,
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
);

CREATE TABLE IF NOT EXISTS silver.accounts (
    id                  INTEGER DEFAULT nextval('seq_silver_accounts') PRIMARY KEY,
    plaid_item_id       INTEGER NOT NULL,
    plaid_account_id    VARCHAR UNIQUE NOT NULL,
    name                VARCHAR NOT NULL,
    official_name       VARCHAR,
    type                VARCHAR NOT NULL,
    subtype             VARCHAR,
    current_balance     DOUBLE,
    available_balance   DOUBLE,
    currency_code       VARCHAR DEFAULT 'USD',
    last_updated        TIMESTAMP,
    is_active           BOOLEAN DEFAULT true,
    interest_rate       DOUBLE,
    min_payment         DOUBLE
);

CREATE TABLE IF NOT EXISTS silver.balance_snapshots (
    id          INTEGER DEFAULT nextval('seq_silver_balance_snapshots') PRIMARY KEY,
    account_id  INTEGER NOT NULL,
    date        DATE NOT NULL,
    balance     DOUBLE NOT NULL,
    UNIQUE (account_id, date)
);

-- Gold: persisted aggregates, full-refreshed after every sync/import batch.

CREATE TABLE IF NOT EXISTS gold.monthly_summary (
    month             DATE PRIMARY KEY,
    income            DOUBLE NOT NULL DEFAULT 0,
    expenses          DOUBLE NOT NULL DEFAULT 0,
    net               DOUBLE NOT NULL DEFAULT 0,
    transaction_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS gold.category_spend (
    month             DATE NOT NULL,
    category          VARCHAR NOT NULL,
    total             DOUBLE NOT NULL DEFAULT 0,
    transaction_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (month, category)
);

CREATE TABLE IF NOT EXISTS gold.top_merchants (
    month             DATE NOT NULL,
    merchant          VARCHAR NOT NULL,
    total             DOUBLE NOT NULL DEFAULT 0,
    transaction_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (month, merchant)
);

CREATE TABLE IF NOT EXISTS gold.net_worth (
    date              DATE PRIMARY KEY,
    total_assets      DOUBLE NOT NULL DEFAULT 0,
    total_liabilities DOUBLE NOT NULL DEFAULT 0,
    net_worth         DOUBLE NOT NULL DEFAULT 0
);
"""


@dataclass
class Account:
    plaid_item_id: int
    plaid_account_id: str
    name: str
    type: str
    id: Optional[int] = None
    official_name: Optional[str] = None
    subtype: Optional[str] = None
    current_balance: Optional[float] = None
    available_balance: Optional[float] = None
    currency_code: str = "USD"
    last_updated: Optional[datetime] = None
    is_active: bool = True


@dataclass
class Transaction:
    plaid_transaction_id: str
    account_id: int
    date: date
    amount: float
    name: str
    id: Optional[int] = None
    merchant_name: Optional[str] = None
    category_primary: Optional[str] = None
    category_detailed: Optional[str] = None
    user_category: Optional[str] = None
    pending: bool = False
    is_transfer: bool = False
    is_income: bool = False
    notes: Optional[str] = None


@dataclass
class Budget:
    name: str
    category: str
    month: date
    amount: float
    id: Optional[int] = None
    rollover: bool = False
