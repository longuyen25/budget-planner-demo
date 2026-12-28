"""Tests for headless folder ingestion: auto-create, latest-statement-wins, dedup."""
from datetime import date

from tests.conftest import insert_account
from app.analysis.folder_ingest import scan_folder, _apply_cc_summary_guarded
from app.analysis.pdf_parser import CreditCardSummary


def _write_csv(path, rows):
    header = "Date,Amount,Description\n"
    path.write_text(header + "".join(rows))


def test_scan_autocreates_account_for_unknown_file(db, tmp_path):
    f = tmp_path / "randombank_checking.csv"
    _write_csv(f, ["01/05/2026,-50.00,Coffee\n", "01/06/2026,1000.00,Paycheck\n"])
    report = scan_folder(db, folder=str(tmp_path))

    assert report.files_imported == 1
    assert len(report.created_accounts) == 1
    # a real silver.accounts row exists and a learned mapping was saved
    assert len(db.df("SELECT * FROM silver.accounts")) == 1
    assert len(db.df("SELECT * FROM file_account_mappings")) == 1
    # both transactions made it through bronze → silver
    assert len(db.df("SELECT * FROM silver.transactions")) == 2


def test_overlapping_files_do_not_duplicate(db, tmp_path):
    _write_csv(tmp_path / "bank_a.csv", ["01/05/2026,-50.00,Coffee\n"])
    _write_csv(tmp_path / "bank_b.csv", ["01/05/2026,-50.00,Coffee\n", "01/06/2026,-20.00,Tea\n"])
    scan_folder(db, folder=str(tmp_path))
    n_coffee = db.fetchone("SELECT COUNT(*) FROM silver.transactions WHERE name = 'Coffee'")[0]
    assert n_coffee == 1   # same date|amount|name → one stable id → not double-counted


def test_rescan_is_idempotent(db, tmp_path):
    _write_csv(tmp_path / "bank_a.csv", ["01/05/2026,-50.00,Coffee\n"])
    scan_folder(db, folder=str(tmp_path))
    before = len(db.df("SELECT * FROM silver.transactions"))
    scan_folder(db, folder=str(tmp_path))   # nothing new
    after = len(db.df("SELECT * FROM silver.transactions"))
    assert before == after == 1


def test_latest_statement_wins_balance_guard(db):
    cc = insert_account(db, plaid_account_id="cc", name="Card",
                        acc_type="credit", subtype="credit card", balance=0)
    newer = CreditCardSummary(last_four="1234", new_balance=2000, min_payment=50,
                              apr=24.0, statement_date=date(2026, 3, 31))
    older = CreditCardSummary(last_four="1234", new_balance=5000, min_payment=80,
                              apr=24.0, statement_date=date(2026, 1, 31))
    _apply_cc_summary_guarded(db, cc, newer)
    _apply_cc_summary_guarded(db, cc, older)   # stale — must be ignored

    row = db.fetchone("SELECT current_balance, balance_as_of FROM silver.accounts WHERE id = ?", [cc])
    assert row[0] == 2000
    assert str(row[1]).startswith("2026-03")
