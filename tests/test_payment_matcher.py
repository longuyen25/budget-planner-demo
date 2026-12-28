"""Tests for cross-account payment matching (checking outflow ↔ card payment credit)."""
from datetime import date

import pandas as pd

from tests.conftest import insert_account, insert_transaction
from app.analysis.payment_matcher import compute_matches, match_cc_payments


def test_compute_matches_pairs_exact_amount_near_date():
    checking = pd.DataFrame([{"id": 1, "date": date(2026, 1, 5), "amount": 300.0,
                              "name": "Online Payment to Card", "is_transfer": True}])
    card = pd.DataFrame([{"id": 2, "date": date(2026, 1, 6), "amount": 300.0,
                          "name": "Payment Thank You"}])
    m = compute_matches(checking, card)
    assert len(m) == 1
    assert m[0]["checking_txn_id"] == 1 and m[0]["card_txn_id"] == 2


def test_compute_matches_when_only_card_side_is_payment():
    # Real card payments often show in checking under opaque names ("Discover", "Bill Pay").
    # The card side is clearly a payment, so the pair should still match.
    checking = pd.DataFrame([{"id": 1, "date": date(2026, 1, 5), "amount": 300.0,
                              "name": "Discover E-Payment", "is_transfer": False}])
    card = pd.DataFrame([{"id": 2, "date": date(2026, 1, 6), "amount": 300.0, "name": "Payment Thank You"}])
    assert len(compute_matches(checking, card)) == 1


def test_compute_matches_skips_when_neither_side_is_payment():
    checking = pd.DataFrame([{"id": 1, "date": date(2026, 1, 5), "amount": 300.0,
                              "name": "Grocery Store", "is_transfer": False}])
    card = pd.DataFrame([{"id": 2, "date": date(2026, 1, 6), "amount": 300.0, "name": "Amazon Refund"}])
    assert compute_matches(checking, card) == []


def test_compute_matches_respects_date_window():
    checking = pd.DataFrame([{"id": 1, "date": date(2026, 1, 1), "amount": 300.0,
                              "name": "autopay", "is_transfer": True}])
    card = pd.DataFrame([{"id": 2, "date": date(2026, 1, 20), "amount": 300.0, "name": "Payment"}])
    assert compute_matches(checking, card) == []   # 19 days apart > window


def test_match_persists_to_db(db):
    chk = insert_account(db, plaid_account_id="chk", name="Checking",
                         acc_type="depository", subtype="checking", balance=5000)
    cc = insert_account(db, plaid_account_id="cc", name="Card",
                        acc_type="credit", subtype="credit card", balance=1000)
    insert_transaction(db, chk, amount=300, is_income=False, is_transfer=True,
                       merchant="Online Payment to Card", plaid_id="ck1", txn_date=date(2026, 1, 5))
    insert_transaction(db, cc, amount=300, is_income=True,
                       merchant="Payment Thank You", plaid_id="cd1", txn_date=date(2026, 1, 6))
    res = match_cc_payments(db)
    assert len(res) == 1
    assert float(res.iloc[0]["amount"]) == 300.0
