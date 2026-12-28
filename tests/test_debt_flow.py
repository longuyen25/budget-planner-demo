"""Tests for debt-flow: adding vs paying off, and auto-derived extra payment."""
from datetime import date

from tests.conftest import insert_account, insert_transaction
from app.database import queries
from app.analysis.debt_flow import debt_flow_summary, recent_avg_paydown


def _credit_card(db, balance=1000.0):
    return insert_account(db, plaid_account_id="cc1", name="Card",
                          acc_type="credit", subtype="credit card", balance=balance)


def test_adding_to_debt(db):
    cc = _credit_card(db)
    insert_transaction(db, cc, amount=500, is_income=False, merchant="Store", plaid_id="c1")
    insert_transaction(db, cc, amount=200, is_income=True, merchant="Payment", plaid_id="p1")
    s = debt_flow_summary(db)
    assert s["direction"] == "adding"
    assert round(s["net"], 2) == 300.0


def test_paying_down(db):
    cc = _credit_card(db)
    insert_transaction(db, cc, amount=100, is_income=False, merchant="Store", plaid_id="c1")
    insert_transaction(db, cc, amount=600, is_income=True, merchant="Payment", plaid_id="p1")
    s = debt_flow_summary(db)
    assert s["direction"] == "paying_down"
    assert round(s["net"], 2) == -500.0


def test_recent_avg_paydown_is_payments_minus_minimums(db):
    cc = _credit_card(db)
    queries.update_account_debt_info(db, cc, 0.20, 100.0)  # min payment $100
    insert_transaction(db, cc, amount=400, is_income=True, merchant="Payment", plaid_id="p1")
    # avg payments (400) minus minimums (100) = 300 extra/month
    assert recent_avg_paydown(db) == 300.0


def test_empty_summary_is_graceful(db):
    s = debt_flow_summary(db)
    assert s["direction"] == "none"
    assert s["months"] == 0
