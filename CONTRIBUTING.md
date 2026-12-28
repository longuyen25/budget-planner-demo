# Contributing to Budget Planner

Thank you for your interest in contributing. This is primarily a personal household finance tool, but improvements, bug reports, and documentation contributions are welcome.

## Getting Started

```bash
git clone <your-fork>
cd budget_planner
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python scripts/seed_demo.py
python main.py --demo
```

For detailed development setup, see [docs/11-contributing.md](docs/11-contributing.md).

## Reporting Issues

Please include:
- macOS version and Python version (`python3 --version`)
- Steps to reproduce
- Whether the issue occurs in demo mode (`python main.py --demo`)
- Any error output from the terminal

Do **not** include real financial data, account names, or transaction details in issue reports. If needed, reproduce the issue in demo mode.

## Pull Requests

Before opening a PR:

1. Run `pytest tests/ -v` — all tests must pass
2. Test in demo mode: `python main.py --demo`, click through all 5 tabs
3. Confirm no sensitive files are staged: `git status` should show no `.env`, `data/`, `*.duckdb`, or `*.pkl` files

Keep PRs focused. A bug fix doesn't need surrounding refactoring. A new report type doesn't need a UI overhaul.

## Code Style

- Standard Python style (PEP 8)
- All SQL in `app/database/queries.py` — no inline SQL elsewhere
- One DuckDB connection per thread — never share `Database` across threads
- No docstrings or explanatory comments; well-named identifiers do the job

## Security Contributions

If you find a security issue — particularly anything related to token storage, encryption, or the OAuth callback server — please open a private issue rather than a public one.
