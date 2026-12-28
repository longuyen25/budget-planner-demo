# Contributing

## Development Setup

```bash
git clone <your-fork>
cd budget_planner

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Seed demo data
python scripts/seed_demo.py
python main.py --demo
```

## Project Structure at a Glance

```
app/
  config.py           — paths and constants
  database/           — DuckDB connection, schema SQL, named query functions
  analysis/           — monthly summary, budget tracker, trends, ML engines
  pipeline/           — bronze → silver → gold ETL transform
  ui/                 — PyQt6 windows, tabs, dialogs, widgets
scripts/
  seed_demo.py        — generates sample_data/ and data/demo.duckdb
tests/                — pytest suite (see below)
docs/                 — markdown documentation (this directory)
sample_data/          — committed synthetic CSV data (safe to publish)
```

## Code Conventions

**No inline SQL.** All SQL lives in `app/database/queries.py`. The UI and analysis layers call named functions, never bare strings.

**One DuckDB connection per thread.** The main thread holds `MainWindow.db`. `AutoImporter` opens its own connection in `run()` and closes it on finish. Never pass a `Database` instance across thread boundaries.

**Use `now()` for timestamps in DML.** DuckDB treats `current_timestamp` as a column reference in UPDATE/INSERT contexts. Use `now()`.

**No ORM.** Query functions return either `pd.DataFrame` (via `.df()`) or Python dataclasses. Keep it plain.

**No comments on what code does.** Add a comment only when the *why* is non-obvious.

## Running Tests

```bash
pytest tests/ -v
```

Tests use an in-memory DuckDB database (`duckdb.connect(":memory:")`) seeded with fixtures from `tests/conftest.py`. No internet connection needed.

```bash
# Run a specific test file
pytest tests/test_analysis.py -v

# Run with coverage
pytest tests/ --cov=app --cov-report=term-missing
```

## Test Coverage Goals

| File | What it tests |
|------|--------------|
| `test_models.py` | Schema creation; settings; accounts; transactions; budgets |
| `test_sync.py` | Transaction upsert idempotency; income flag; balance snapshots |
| `test_pipeline.py` | Bronze → silver promotion; transform pipeline correctness |
| `test_analysis.py` | MonthlySummaryEngine, BudgetTracker, TrendEngine output correctness |
| `test_ml.py` | Forecaster fallback behavior; AnomalyDetector thresholds; RecurringDetector interval matching; Categorizer training + prediction |

## Making Changes

1. **Analysis changes** — update `app/analysis/`, update corresponding test, verify demo mode still renders the affected tab correctly
2. **Schema changes** — update `app/database/schema.py` (new `CREATE TABLE` or `ALTER`), update `app/database/queries.py`, update `docs/05-database-schema.md`
3. **UI changes** — test in demo mode (`python main.py --demo`) before committing; check all 5 tabs for regressions

## Pull Request Checklist

- [ ] `pytest tests/ -v` passes
- [ ] `python main.py --demo` launches and all tabs render without errors
- [ ] No `.env`, `data/`, `*.duckdb`, or `*.pkl` files in the commit
- [ ] Any new SQL is in `queries.py`, not inline
- [ ] Docs updated if you changed behavior, schema, or configuration

## Adding a New Report

1. Add the query function to `app/database/queries.py`
2. Add the rendering method to `app/ui/reports_tab.py` — follow the pattern of the existing `_render_*` methods
3. Add the report name to the selector list in `ReportsTab.__init__`
4. Add a test in `test_analysis.py` verifying the query returns the expected columns

## Environment Variables

No environment variables are required. The app is fully local — no API keys needed.
