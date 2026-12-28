# Demo Mode

Demo mode lets anyone run the full app — all tabs, charts, and ML insights — with zero setup. No `.env` file, no real bank data.

## Running Demo Mode

```bash
# One-time: generate the demo database (takes ~5 seconds)
python scripts/seed_demo.py

# Launch the app in demo mode
python main.py --demo
```

A yellow banner appears at the top of the window:  
`⚠ Demo Mode — no real financial data`

All features work: budgets, reports, forecasts, anomaly detection, recurring detection.

## What's Different in Demo Mode

| Normal mode | Demo mode |
|-------------|-----------|
| Uses `data/budget.duckdb` | Uses `data/demo.duckdb` |
| Imports from `~/Documents/bank_statements/` | Static seeded data — no imports |

## Synthetic Data

`scripts/seed_demo.py` invents a household that earns slightly more than it spends. It uses a fixed random seed, so running it twice on the same day gives the same data.

| File | Contents |
|------|----------|
| `accounts.csv` | Checking, savings and three credit cards |
| `transactions.csv` | 13 months: two paychecks a month, ten fixed bills, and everyday spending on random days |
| `budgets.csv` | Monthly targets for 8 categories, close enough to actual spending that some months go over |

## Regenerating Demo Data

To refresh the data so it ends today:

```bash
python scripts/seed_demo.py
```

This overwrites `data/demo.duckdb` and rewrites the CSVs in `sample_data/`. The CSVs are committed to the repo; `data/demo.duckdb` is gitignored (generated at runtime).

## Safe to Publish

The `sample_data/` directory is committed to the public repo. All names, amounts, and patterns are randomly generated — there is no real PII, no real account numbers, no real bank data. You can safely screenshot and share any part of the demo mode UI.
