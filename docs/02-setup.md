# Setup Guide

## Prerequisites

- Python 3.11 or later — download from [python.org](https://python.org) if needed
- macOS (primary target; Linux/Windows untested)

## Installation

Download or clone the project, then run from the project directory:

```bash
bash install.sh
```

The script will:
1. Verify Python 3.11+
2. Create a `.venv` virtual environment
3. Install all dependencies from `requirements.txt`
4. Generate demo data (`data/demo.duckdb`)
5. Place two launchers on your Desktop:
   - **Budget Planner.command** — real data, reads from `~/Documents/bank_statements/`
   - **Budget Planner - Demo.command** — synthetic demo data

First time you double-click a `.command` file, macOS will ask for confirmation — right-click → **Open**, then click **Open** in the security dialog. Double-clicks work normally after that.

## Demo Mode (No Setup Required)

Double-click **Budget Planner - Demo** on your Desktop. All features work with synthetic data.

To re-seed the demo database at any time:

```bash
source .venv/bin/activate
python scripts/seed_demo.py
```

## Importing Real Bank Data

1. Download statements from your bank's website (OFX, QFX, CSV, or PDF format)
2. Drop them into `~/Documents/bank_statements/`
3. The app detects new files within seconds and imports automatically

On first import of a file from an account not yet in the app, you'll be prompted to assign it to an account (or create a new one). After that, the filename pattern is remembered.

## Running Tests

```bash
source .venv/bin/activate
pytest tests/ -v
```

Tests use an in-memory DuckDB database — no internet connection needed.
