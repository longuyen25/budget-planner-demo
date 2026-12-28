# Overview

Budget Planner is a local desktop application for tracking household income and expenses. It imports transaction data from bank statement files (OFX, QFX, CSV, PDF), stores all data in a local [DuckDB](https://duckdb.org) database, and provides budgeting tools and ML-powered insights — with no data ever leaving your machine.

## Architecture

```
┌─────────────────────────────────────────────────┐
│                   main.py                       │
│            (entry point, --demo flag)           │
└──────────────────────┬──────────────────────────┘
                       │
              ┌────────▼────────┐
              │   MainWindow    │
              │  (PyQt6 tabs)   │
              └────────┬────────┘
                       │
    ┌──────────────────▼──────────────────┐
    │           Database (DuckDB)         │
    │         data/budget.duckdb          │
    └──────────┬──────────────┬───────────┘
               │              │
    ┌──────────▼──┐    ┌──────▼──────────┐
    │ AutoImporter│    │ Analysis / ML   │
    │ (file watch,│    │ (pandas,        │
    │  OFX/CSV/   │    │  statsmodels,   │
    │  PDF parse) │    │  scikit-learn)  │
    └─────────────┘    └─────────────────┘
```

## Key Design Decisions

| Decision | Rationale |
|----------|-----------|
| DuckDB over SQLite | Columnar storage makes aggregations (monthly totals, category rollups) significantly faster; `conn.execute(sql).df()` returns pandas DataFrames directly |
| No SQLAlchemy ORM | Plain SQL + dataclasses — less abstraction, simpler debugging, better DuckDB compatibility |
| File-based import only | No third-party API dependencies; works with any bank that offers statement downloads |
| QThread for background work | PyQt6's event loop doesn't compose with asyncio; QThread + signals is the idiomatic pattern |
| Medallion architecture | bronze → silver → gold keeps raw data immutable, makes re-processing safe |

## Tech Stack

| Layer | Library |
|-------|---------|
| GUI | PyQt6 |
| Database | DuckDB |
| File parsing | ofxparse, pdfplumber, pandas |
| Charts | matplotlib (embedded via FigureCanvasQTAgg) |
| Data analysis | pandas |
| Forecasting | statsmodels (ARIMA) |
| Anomaly / ML | scikit-learn |
| File watching | watchdog |
