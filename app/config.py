"""
Application-wide configuration.

All paths and feature flags are centralised here.
"""
import shutil
import sys
from pathlib import Path

# ── File paths ────────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).resolve().parent.parent   # project root

# A packaged .app bundle gets replaced wholesale on every rebuild/update, so
# runtime data (the DuckDB file, imported statements) can't live inside it —
# it needs to live in the standard per-user data directory instead. Running
# from source (`python main.py`), DATA_DIR stays next to the project as before.
if getattr(sys, "frozen", False):
    DATA_DIR = Path.home() / "Library" / "Application Support" / "BudgetPlanner"
else:
    DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)         # create on first run

if getattr(sys, "frozen", False):
    _legacy_data_dir = BASE_DIR / "data"
    if _legacy_data_dir.is_dir():
        for _f in _legacy_data_dir.iterdir():
            _dest = DATA_DIR / _f.name
            if _f.is_file() and not _dest.exists():
                shutil.copy2(_f, _dest)

DB_PATH       = str(DATA_DIR / "budget.duckdb")    # real-data database
DEBT_DB_PATH  = str(DATA_DIR / "debt.duckdb")      # simplified debt-focus build's own database
DEMO_DB_PATH  = str(DATA_DIR / "demo.duckdb")      # demo-mode database (seed data)
MODEL_PATH    = str(DATA_DIR / "category_model.pkl") # persisted ML classifier

# ── Directory watched for automatic bank statement imports ────────────────────
# A dedicated, easy-to-find folder on the Desktop. Created on first scan
# (see app.analysis.folder_ingest.scan_folder) so the user always has somewhere
# obvious to drop downloaded statements.
STATEMENTS_DIR = Path.home() / "Desktop" / "Bank Statements"

# ── Runtime constants ─────────────────────────────────────────────────────────
APP_VERSION = "0.0.0"

# ── ML engine thresholds ──────────────────────────────────────────────────────
MIN_OVERRIDES_FOR_ML = 50   # minimum user-corrected categories before training the classifier
ML_RETRAIN_INTERVAL  = 20   # retrain after every N new corrections
MIN_MONTHS_FOR_FORECAST   = 3   # months of history required before forecasting
MIN_TRANSACTIONS_FOR_ANOMALY = 10  # minimum transactions per category for Z-score anomaly detection
