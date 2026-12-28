# Changelog

All notable changes to Budget Planner are documented here.  
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

---

## [0.1.0] — 2026-04-18

### Summary

Quality-of-life release focused on categorization accuracy, new bank PDF support,
dashboard improvements, and a handful of data-pipeline bug fixes. No breaking
schema changes — existing databases migrate automatically on startup.

---

### Added

- **PNC Virtual Wallet Spend PDF parser** — extracts transactions from PNC checking
  statements. Section headers (`Deposits and Other Additions`, `Online and Electronic
  Banking Deductions`, etc.) determine income vs. expense classification. Amount
  precedes description on each line (opposite of credit card format).
- **Dismiss button on deferred-interest promo banner** — the Dashboard ⚠ alert
  can now be dismissed for the session with a ✕ button.
- **Rebuild Reports toolbar button** — `Ctrl+Shift+R` triggers a full pipeline
  re-run and category backfill without reopening an import dialog. Also available
  under the File menu.
- **Remove Duplicate Transactions** under the File menu — scans `silver.transactions`
  for rows sharing the same `plaid_transaction_id` and collapses them, preserving
  any user-supplied category or notes from either copy.
- **"Mark all [name] as Transfer" bulk action** — right-click any transaction in
  the Transactions tab to flag every row with that merchant name as a transfer in
  one step.
- **Smart category picker** — category dropdown in the Transactions tab is now
  searchable and sorted by frequency of use for that account.
- **Discretionary spending trends on Dashboard** — the Insights panel now shows
  month-over-month Dining, Entertainment, Shopping, and Personal Care trends
  (↑/↓ with dollar and percent delta) instead of the anomaly list.
- **Keyword auto-categorization at import time** — the Import Dialog now calls
  `guess_category()` for PDF and CSV rows that have no bank-supplied category,
  so transactions like "PNC Pymt" land in Loan Payment instead of Other.
- **Category backfill on Rebuild Reports** — `_rebuild_reports()` now backfills
  `category_primary` for any existing transactions that were imported without a
  category before keyword matching was wired up.

---

### Fixed

- **COALESCE type error in dedup** — `pandas NaN` (float) was passed as a SQL
  parameter to `COALESCE(user_category, ?)` where the column is VARCHAR. DuckDB
  raised `Binder Error: Cannot mix values of type VARCHAR and DOUBLE`. Fixed by
  converting `NaN` → `None` via `pd.isna()` before binding.
- **Promo banner ✕ button invisible** — `setStyleSheet(raw_css)` on the banner
  `QFrame` cascaded background/color rules to its `QPushButton` child, hiding the
  text. Fixed by scoping the selector to `QFrame { … }`.
- **Gold tables not refreshing after single-row deletes** — deleting a transaction
  row-by-row from the Transactions tab did not trigger `silver_to_gold()`, so
  dashboard totals were stale until the next import. Fixed.
- **DuckDB GROUP BY error in Expenses tab** — largest-transaction sub-query had
  a non-aggregated column not in GROUP BY. Fixed.
- **Expenses tab crash on open** — `refresh()` was not called during `__init__`,
  causing a `NoneType` error when the tab rendered before data was loaded.
- **CC statement popup appearing every startup** — the "credit card info detected"
  panel was re-showing on subsequent launches for PDFs already in the DB. Fixed
  by checking whether the statement was already imported before showing the panel.
- **WF popup re-triggering on every sync** — a double `needs_assignment` signal
  emission caused the account-assignment dialog to appear after every background
  sync, not just on genuinely new unknown files.
- **Duplicate transaction rows in Transactions tab** — fixed a query join that
  produced multiple rows per transaction when an account had more than one
  balance snapshot.
- **"Transfer" not shown in category column** — rows with `is_transfer = true`
  displayed their raw `category_primary` instead of the word "Transfer". Fixed.
- **Category lost after dedup** — the dedup routine was overwriting `user_category`
  with `NULL` on the surviving row when the kept copy had no user category but the
  discarded copy did. Fixed.
- **Mortgage auto-budget suggested too little** — "DirectPayment - PNC
  Pymt" matched no keyword so it landed in Other, excluding it from
  `gold.category_spend["Loan Payment"]`. Fixed by adding `pnc pymt` / `pnc mortgage`
  keywords and wiring `guess_category()` into the import path.
- **Stuck "pending" imports** — files that failed mid-parse left a pending state
  that blocked re-import attempts. Fixed by clearing pending state on parse error.

---

### Changed

- `TrendEngine.category_trends()` — new method on the existing `TrendEngine` class;
  returns month-over-month delta and direction for every spend category using the
  two most recent complete months from `gold.category_spend`.

---

## [0.0.0] — 2026-04-18 — Initial release

### Summary

First working end-to-end build. Core data pipeline, UI, file import, and analysis
engines are all wired together. Medallion architecture (Bronze/Silver/Gold) is
implemented and migration tooling is included. All data comes from locally-downloaded
statement files (OFX, CSV, PDF). No third-party API connections.

---

### Added — Data Layer

- **DuckDB medallion architecture** with three schema layers in a single file:
  - `bronze` — append-only raw ingestion layer. Every transaction from every
    source (CSV, OFX, PDF) is stored here as raw JSON before processing.
  - `silver` — cleaned, deduplicated, enriched canonical tables (`transactions`,
    `accounts`, `balance_snapshots`). Structure mirrors the original root tables
    but lives in a named schema with no FK constraints (integrity enforced by
    the pipeline, not the DB).
  - `gold` — persisted, fully-refreshed aggregates: `monthly_summary`,
    `category_spend`, `top_merchants`, `net_worth`. These are what the
    dashboard queries — fast reads, no per-query aggregation.
- **`TransformPipeline`** (`app/pipeline/transform.py`) — ETL class with three
  public methods:
  - `bronze_to_silver(db)` — parses raw JSON from bronze, upserts to silver
  - `silver_to_gold(db)` — full DELETE + INSERT refresh of all four gold tables
  - `run(db)` — runs both in sequence
- **`scripts/migrate_to_medallion.py`** — one-time migration for existing databases.
  Backfills bronze from legacy root tables, copies to silver, populates gold,
  then renames root tables to `_legacy_*`. Creates a `.pre-medallion.bak` backup
  automatically.
- **Inline schema migrations** in `Database._migrate()` — `ALTER TABLE … ADD COLUMN
  IF NOT EXISTS` runs on every startup, safe to re-run on any existing database.

---

### Added — File Import

- Supported formats: OFX, QFX, CSV (Chase, Citi, BofA, PNC, Wells Fargo,
  generic), PDF (Chase credit card statements).
- **AutoImporter** (`app/analysis/auto_importer.py`) — background thread that
  watches `~/Documents/bank_statements/` for new files. Automatically assigns
  accounts using a three-tier heuristic: learned filename mapping → last-4-digits
  fingerprint → institution + filename keywords.
- Learned account mappings persist to `file_account_mappings` so files with the
  same naming pattern are always assigned automatically after the first import.
- **Transfer detection for CSV/OFX**: regex pattern catches `transfer`, `xfer`,
  `credit card payment`, `online payment to`, `online transfer to`, `autopay`.
  Chase CSV "Payment" and "Transfer" category values are also flagged.
- Bronze-first write path for all file imports — rows go to `bronze.raw_transactions`
  with `source = 'csv' | 'ofx' | 'pdf'`, pipeline runs once per batch at end of
  scan (not per file).
- **Rescan without confirmation dialogs** — triggered rescans and resyncs silently
  re-process all files; no per-file confirmation popups.
- PDF credit card summary extraction: balance, APR, minimum payment, and
  promotional balance details are parsed from statement PDFs and offered to
  update the account record.

---

### Added — Analysis Engines

- **MonthlySummaryEngine** — reads from `gold.monthly_summary` and
  `gold.category_spend`. Methods: `get_monthly_totals()`, `get_current_month_summary()`,
  `get_recent_transactions()` (silver, individual rows not in gold).
- **TrendEngine** — reads from `gold.category_spend`, `gold.top_merchants`,
  `gold.net_worth`. Methods: `rolling_average()`, `yoy_comparison()`,
  `top_merchants()`, `net_worth_over_time()`, `spending_by_category()`.
- **BudgetTracker** — budget vs. actual by category for any month. Supports
  rollover budgets and over-budget detection.
- **AnomalyEngine** — Z-score detection for unusually large transactions within
  each category. Requires `MIN_TRANSACTIONS_FOR_ANOMALY = 10` per category.
- **RecurringEngine** — identifies recurring charges by merchant + amount
  clustering, estimated frequency, and next expected charge date.
- **Forecaster** — 3-month rolling average spend per category. Requires
  `MIN_MONTHS_FOR_FORECAST = 3` months of history.
- **DebtPayoffEngine** — avalanche and snowball payoff schedules with total
  interest calculations across all debt accounts.
- **ML auto-categorizer** — TF-IDF + logistic regression trained on the user's
  own category corrections. Activates after `MIN_OVERRIDES_FOR_ML = 50`
  corrections. Model persisted to `data/category_model.pkl`.

---

### Added — UI (PyQt6)

- **Dashboard tab** — net worth summary, income vs. expenses chart, top spending
  categories, recent transactions.
- **Transactions tab** — full transaction list with date/account/category/search
  filters, inline category editing, transfer and income flag toggles, notes field.
  Running balance column for credit accounts.
- **Accounts tab** — account list with current balance, institution, type. Import
  statements, reprocess accounts, delete with cascade.
- **Budgets tab** — create/edit/delete budgets by category and month. Visual
  progress bars, over-budget highlighting, copy previous month's budgets.
- **Reports tab** — rolling average chart, year-over-year comparison, top
  merchants, spending by category.
- **Debt tab** — avalanche vs. snowball payoff comparison, total interest saved,
  monthly payment schedule.
- **Import Dialog** — manual file import with preview table (new vs. duplicate
  rows highlighted), account assignment, PDF credit card info panel.
- Status bar with import progress and last-scan timestamp.

---

### Added — Security

- No telemetry, no cloud sync, no analytics. All data stays on device.

---

### Added — Testing

- Tests across 5 test modules, all using in-memory DuckDB. No internet required.
- `test_models.py` — schema creation, settings, accounts, transactions, budgets.
- `test_sync.py` — upsert idempotency, income flag, balance snapshots.
- `test_analysis.py` — monthly summary, budget tracker, trend engine. Gold tables
  refreshed via `TransformPipeline.silver_to_gold()` before each assertion.
- `test_pipeline.py` — bronze ingestion dedup, bronze→silver transforms,
  idempotency, amount updates on conflict, orphan account skipping, gold full
  refresh, transfer exclusion, net worth calculation.
- `test_ml.py` — categoriser normalisation, model training (skipped if not
  enough data).

---

### Added — Developer Tooling

- `scripts/seed_demo.py` — generates synthetic 12-month transaction history
  across 4 accounts for demo mode.
- `install.sh` — one-command setup: creates `.venv`, installs deps, seeds demo
  DB, creates Desktop launchers.
- `docs/` — Markdown guides covering architecture, setup, security, database
  schema, analysis engines, ML, UI walkthrough, demo mode, and contributing.

---

### Known Limitations (v0.0.0)

1. **macOS only** — primary target; Linux/Windows untested.

2. **Account write path is not bronze-first** — Accounts are upserted directly
   to `silver.accounts` via `upsert_account()`. Only transactions follow the
   full bronze → silver → gold pipeline. This is a planned improvement.

3. **Gold tables empty before first import** — On a fresh install with no data
   yet, the dashboard shows all zeros. Running any file import triggers the
   pipeline and populates them. There is no fallback that reads from silver when
   gold is empty.

4. **`silver_to_gold()` is a full refresh** — Every pipeline run deletes and
   re-inserts all four gold tables. Correct and fast at personal-scale data
   (< 10k transactions).

5. **Transfer detection is conservative** — The regex catches the most common
   patterns but may miss institution-specific phrasing. Incorrectly-categorised
   transfers can be manually toggled in the Transactions tab.

6. **PDF parser tested on Chase/Amazon** — Other banks, updated statement
   templates, or differently-formatted PDFs may fail to parse. OFX/QFX imports
   are more reliable for institutions that support them.

7. **ML categoriser cold start** — The ML model is disabled until the user has
   made at least 50 manual category corrections. New installs rely on the
   category values embedded in CSV/OFX files.

8. **No Windows/Linux install script** — `install.sh` is written for macOS/bash.
   Windows and Linux users must set up the virtual environment manually.
