"""
Cross-account reconciliation: match the credit-card payment you made (an outflow from a
checking/depository account) to the corresponding payment credit on the credit-card account.

This is the only sensible cross-account match — individual purchases live only on the card
and never touch checking. Matching lets the Debt Trajectory view confirm payments aren't
double-counted and show your true paydown.

Matching rule: a checking outflow that looks like a card payment (is_transfer, or name matches
the conservative transfer regex) is paired with a credit-account payment credit of the same
amount (±1¢) within ±N days. Greedy nearest-date assignment; each transaction is used once.
"""
from datetime import date, timedelta
from typing import Optional

import pandas as pd

import re

from app.analysis.importer import _TRANSFER_RE
from app.database.queries import clear_payment_matches, save_payment_matches, get_payment_matches

DAY_WINDOW = 5
AMOUNT_TOL = 0.01

# Card-side payment credits are reliably labelled ("PAYMENT - THANK YOU", "AUTOPAY",
# "PAYMENT RECEIVED"). Used to confirm the credit side is a payment, not a refund.
_CARD_PAYMENT_RE = re.compile(
    r'\b(payment|thank\s*you|autopay|auto\s*pay|e-?payment|online\s+payment|pymt)\b',
    re.IGNORECASE,
)


def _looks_like_card_payment(name: str, is_transfer: bool) -> bool:
    return bool(is_transfer) or bool(_TRANSFER_RE.search(str(name or "")))


def _is_card_payment_credit(name: str) -> bool:
    return bool(_CARD_PAYMENT_RE.search(str(name or "")))


def _checking_outflows(db) -> pd.DataFrame:
    return db.df("""
        SELECT t.id, t.date, t.amount, t.name, t.is_transfer, a.name AS account
        FROM silver.transactions t
        JOIN silver.accounts a ON t.account_id = a.id
        WHERE a.type NOT IN ('credit', 'loan')
          AND t.is_income = false
        ORDER BY t.date, t.id
    """)


def _card_payment_credits(db) -> pd.DataFrame:
    return db.df("""
        SELECT t.id, t.date, t.amount, t.name, a.name AS account
        FROM silver.transactions t
        JOIN silver.accounts a ON t.account_id = a.id
        WHERE a.type = 'credit'
          AND t.is_income = true
        ORDER BY t.date, t.id
    """)


def compute_matches(checking_df: pd.DataFrame, card_df: pd.DataFrame,
                    day_window: int = DAY_WINDOW, amount_tol: float = AMOUNT_TOL) -> list[dict]:
    """Pure matching over two frames (no DB) so it is unit-testable.

    Each frame needs columns: id, date, amount, name (+ is_transfer on checking_df).
    Returns a list of {checking_txn_id, card_txn_id, amount, matched_on, confidence}.
    """
    matches: list[dict] = []
    if checking_df.empty or card_df.empty:
        return matches

    cards = card_df.to_dict("records")
    used_cards: set = set()

    for ck in checking_df.to_dict("records"):
        ck_pay = _looks_like_card_payment(ck.get("name"), ck.get("is_transfer", False))
        ck_date = _as_date(ck["date"])
        ck_amt = float(ck["amount"])

        best = None
        best_key = None
        for cd in cards:
            if cd["id"] in used_cards:
                continue
            # Accept the pair only if at least one side is clearly a payment: the checking
            # outflow looks like a transfer/autopay, OR the card credit is named "PAYMENT".
            # This catches real payments shown as "Discover" / "Bill Pay" in checking, where
            # only the card side is obviously a payment.
            if not (ck_pay or _is_card_payment_credit(cd.get("name"))):
                continue
            if abs(float(cd["amount"]) - ck_amt) > amount_tol:
                continue
            day_diff = abs((_as_date(cd["date"]) - ck_date).days)
            if day_diff > day_window:
                continue
            amt_diff = abs(float(cd["amount"]) - ck_amt)
            key = (day_diff, amt_diff)
            if best_key is None or key < best_key:
                best_key, best = key, cd

        if best is not None:
            used_cards.add(best["id"])
            day_diff = best_key[0]
            both = ck_pay and _is_card_payment_credit(best.get("name"))
            confidence = round(max(0.5, (1.0 if both else 0.85) - (day_diff / (day_window + 1)) * 0.4), 3)
            matches.append({
                "checking_txn_id": int(ck["id"]),
                "card_txn_id": int(best["id"]),
                "amount": round(ck_amt, 2),
                "matched_on": ck_date,
                "confidence": confidence,
            })

    return matches


def match_cc_payments(db, persist: bool = True) -> pd.DataFrame:
    """Recompute checking↔card payment matches and (by default) persist them.

    Returns the matched pairs as a DataFrame (via get_payment_matches when persisted,
    otherwise a frame built from the computed list)."""
    checking = _checking_outflows(db)
    cards = _card_payment_credits(db)
    matches = compute_matches(checking, cards)

    if persist:
        clear_payment_matches(db)
        if matches:
            save_payment_matches(db, matches)
        return get_payment_matches(db)

    return pd.DataFrame(matches)


def _as_date(v) -> date:
    if isinstance(v, date):
        return v
    if hasattr(v, "date"):
        return v.date()
    return pd.to_datetime(v).date()
