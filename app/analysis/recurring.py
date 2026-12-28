import os
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional
import pandas as pd
import numpy as np

from app.database.connection import Database

FREQUENCY_DAYS = {
    "weekly": 7,
    "biweekly": 14,
    "monthly": 30,
    "quarterly": 91,
    "annual": 365,
}

# Wide tolerance so seasonal/variable-amount bills (utilities, tuition with a mid-year
# rate change) still cluster as one recurring item instead of fragmenting into
# singleton amounts that never reach the 2-occurrence minimum.
_AMOUNT_TOLERANCE = 0.45
# A cluster whose min/max amount differ by more than this is flagged "variable"
# rather than shown as one flat dollar figure.
_VARIABLE_SPREAD = 0.10
_GAP_MIN_DAYS, _GAP_MAX_DAYS = 20, 45  # "monthly-ish" cadence window

# Averages only use data from this date on, so a "typical month" is not diluted by
# an older period that no longer reflects the household. Pattern *detection* still
# uses full history, because a monthly bill needs 2+ occurrences to be recognized.
AVERAGING_WINDOW_START = "2025-01-01"

# Card payments, interest, and fees aren't spending on anything — a payment posts on
# both the checking side (outflow) and the card side (payment-received), and neither
# represents a recurring *bill* worth surfacing here.
_EXCLUDE_RE = re.compile(
    r"ONLINE PAYMENT|PAYMENT THANK YOU|PAYMENT - THANK YOU|AUTOPAY|"
    r"INTEREST CHARG|INTEREST FEE|FINANCE CHARGE|PAYMENT CONF#|MOBILE PAYMENT|"
    r"WEB PAYMENT|ELECTRONIC PAYMENT|^PURCHASE\s+AUTHORIZED|CREDIT CRD|CRD EPAY|"
    r"ONLINE PMT|SYF PAYMNT|AUTO PYMT|BANK OF AMERICA PAYMENT|"
    r"ZELLE TO|VENMO PAYMENT|IRS USATAXPYMT|"
    r"ANNUAL MEMBERSHIP FEE|ATM WITHDRAWAL|FOREIGN TRANSACTION FEE|LATE FEE|"
    r"SYNCHRONY BANK PAYMENT|PURCHASE RETURN",
    re.IGNORECASE,
)

_LEADING_DATE_RE = re.compile(r'^\d{1,2}/\d{1,2}\s+')
_ANY_DATE_RE = re.compile(r'\d{1,2}/\d{1,2}/\d{2,4}')
_LONG_DIGITS_RE = re.compile(r'#?\d{4,}')
# Alphanumeric reference/confirmation codes (e.g. "C26197", "2WLHY3LTLW6VC56") -
# a mix of letters and digits that _LONG_DIGITS_RE (digits-only) misses, causing
# the same recurring bill to get a unique, never-repeating token each month.
_ALNUM_REF_RE = re.compile(r'\b(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{5,}\b')
_PHONE_RE = re.compile(r'\b\d{3}[- ]?\d{3}[- ]?\d{4}\b')
_TRAILING_STATE_RE = re.compile(
    r'\s+(AR|CA|NY|TX|CO|FL|WA|IL|GA|OH|PA|NC|MI|VA|MN)\s*$'
)
# Some banks append the account holder's name to memo text inconsistently, which
# would split one bill into two. Set ACCOUNT_HOLDER_NAMES="JANE,DOE" in .env to strip it.
_HOLDER_NAMES = [n.strip().upper() for n in os.environ.get("ACCOUNT_HOLDER_NAMES", "").split(",") if n.strip()]
_TRAILING_NAME_RE = re.compile(
    r'(\s+(' + '|'.join(map(re.escape, _HOLDER_NAMES)) + r'))+\s*$'
) if _HOLDER_NAMES else None
_STARS_RE = re.compile(r'[*#]+')
_WS_RE = re.compile(r'\s+')


def normalize_merchant(name: Optional[str]) -> str:
    """Strip dates, reference/card numbers, and trailing state codes so the same
    merchant clusters together across statements that embed different per-transaction
    reference digits into the raw description."""
    if not name:
        return ""
    n = name.upper()
    n = _LEADING_DATE_RE.sub('', n)
    n = _ANY_DATE_RE.sub('', n)
    n = _LONG_DIGITS_RE.sub('', n)
    n = _ALNUM_REF_RE.sub('', n)
    n = _PHONE_RE.sub('', n)
    n = _TRAILING_STATE_RE.sub('', n)
    if _TRAILING_NAME_RE:
        n = _TRAILING_NAME_RE.sub('', n)
    n = _STARS_RE.sub(' ', n)
    return _WS_RE.sub(' ', n).strip()


@dataclass
class RecurringItem:
    merchant: str
    amount: float          # average amount
    min_amount: float
    max_amount: float
    is_variable: bool      # True if amount swings > _VARIABLE_SPREAD (utilities, etc.)
    frequency: str
    occurrences: int
    last_date: date
    next_expected_date: date
    confidence: float
    category: str
    account: str


class RecurringDetector:
    def __init__(self, db: Database):
        self.db = db

    def _prepared_transactions(self) -> pd.DataFrame:
        df = self.db.df("""
            SELECT t.id, t.name, t.merchant_name,
                   COALESCE(t.user_category, t.category_primary, 'Other') AS category,
                   t.amount, t.date, a.name AS account
            FROM silver.transactions t
            JOIN silver.accounts a ON t.account_id = a.id
            WHERE NOT t.is_income AND NOT t.is_transfer AND NOT t.pending
        """)
        if df.empty:
            return df

        df = df[~df["name"].str.contains(_EXCLUDE_RE, na=False)]
        df["display_name"] = df.apply(
            lambda r: r["merchant_name"] if pd.notna(r["merchant_name"])
            else normalize_merchant(r["name"]).title(),
            axis=1,
        )
        # Grouping/dismissal key is ALWAYS derived from the raw name (never
        # merchant_name), because merchant_name's presence is inconsistent across
        # sync sources and even across months for the same real merchant (e.g. Plaid
        # supplying "Example Mortgage" for one month's row but nothing for the other
        # five). Keying on merchant_name when present would silently split one real
        # recurring bill into two never-qualifying single-occurrence groups.
        df["group_key"] = df["name"].apply(lambda n: normalize_merchant(n).upper())
        whole_merchant_dismissed, cluster_dismissed = _dismissed_merchants(self.db)
        df = df[~df["group_key"].isin(whole_merchant_dismissed)]
        return df

    def detect_recurring(self) -> list[RecurringItem]:
        df = self._prepared_transactions()
        if df.empty:
            return []

        _, cluster_dismissed = _dismissed_merchants(self.db)
        results = []
        for merchant_key, group in df.groupby("group_key"):
            group = group.sort_values("date")
            display_name = group["display_name"].iloc[-1]  # most recent spelling wins
            for cluster in _cluster_by_amount(group):
                if len(cluster) < 2:
                    continue
                cluster_amount = cluster["amount"].mean()
                if _is_cluster_dismissed(merchant_key, cluster_amount, cluster_dismissed):
                    continue
                item = _analyze_pattern(display_name, cluster)
                if item and item.confidence >= 0.4:
                    results.append(item)

        return sorted(results, key=lambda r: r.amount, reverse=True)

    def claimed_transaction_ids(self) -> set[int]:
        """Ids of every transaction from a merchant detect_recurring() recognized as
        a Fixed Bill, so category_averages.py can exclude them and avoid double-
        counting the same real dollars under both Fixed Bills and Discretionary.

        Claims by MERCHANT, not by exact amount-cluster: the clustering is
        amount-tolerance-based, so a rate change (a bill's payment amount shifting
        between months) can split the same real bill across two clusters, one too
        small to independently qualify. That month's charge would otherwise slip
        through unclaimed and get double-counted. Once any cluster for a merchant
        qualifies, every non-dismissed transaction from that merchant is claimed.
        """
        df = self._prepared_transactions()
        if df.empty:
            return set()

        _, cluster_dismissed = _dismissed_merchants(self.db)
        claimed: set[int] = set()
        for merchant_key, group in df.groupby("group_key"):
            group = group.sort_values("date")
            display_name = group["display_name"].iloc[-1]
            clusters = _cluster_by_amount(group)
            qualifying = []
            for cluster in clusters:
                if len(cluster) < 2:
                    continue
                cluster_amount = cluster["amount"].mean()
                if _is_cluster_dismissed(merchant_key, cluster_amount, cluster_dismissed):
                    continue
                item = _analyze_pattern(display_name, cluster)
                if item and item.confidence >= 0.4:
                    qualifying.append(cluster)
            if not qualifying:
                continue
            for cluster in clusters:
                cluster_amount = cluster["amount"].mean()
                if _is_cluster_dismissed(merchant_key, cluster_amount, cluster_dismissed):
                    continue
                claimed.update(cluster["id"].tolist())
        return claimed


def _cluster_by_amount(group: pd.DataFrame) -> list[pd.DataFrame]:
    clusters: list[list] = []
    for _, row in group.sort_values("date").iterrows():
        amt = row["amount"]
        placed = False
        for cluster in clusters:
            if abs(amt - cluster[0]["amount"]) / max(cluster[0]["amount"], 0.01) <= _AMOUNT_TOLERANCE:
                cluster.append(row)
                placed = True
                break
        if not placed:
            clusters.append([row])
    return [pd.DataFrame(c) for c in clusters]


def _analyze_pattern(merchant: str, rows: pd.DataFrame) -> Optional[RecurringItem]:
    dates = pd.to_datetime(rows["date"]).dt.date.tolist()
    if len(dates) < 2:
        return None

    gaps = [(dates[i + 1] - dates[i]).days for i in range(len(dates) - 1)]
    mean_gap = np.mean(gaps)
    std_gap = np.std(gaps) if len(gaps) > 1 else 0

    if not (_GAP_MIN_DAYS <= mean_gap <= _GAP_MAX_DAYS):
        return None

    amounts = rows["amount"].tolist()
    min_amt, max_amt = min(amounts), max(amounts)
    is_variable = (max_amt - min_amt) / max(max_amt, 0.01) > _VARIABLE_SPREAD

    confidence = max(0.0, 1.0 - (std_gap / max(mean_gap, 1)))
    last = max(dates)
    step = timedelta(days=round(mean_gap))
    next_date = last + step
    # If the data lags (a bill missed a cycle, or the last statement predates
    # today by more than one gap), roll forward until we land on the actual
    # next upcoming date instead of a stale one already in the past.
    today = date.today()
    while next_date < today:
        next_date += step

    # Use the average of the most recent 3 occurrences, not the full history, so a
    # bill whose rate changed (tuition that dropped mid-year) reflects what it
    # actually costs now rather than blending in a superseded rate. For genuinely
    # seasonal bills (electric) this still smooths out a single unusually high/low month.
    recent_amounts = amounts[-3:]
    current_amount = round(sum(recent_amounts) / len(recent_amounts), 2)

    return RecurringItem(
        merchant=merchant,
        amount=current_amount,
        min_amount=round(min_amt, 2),
        max_amount=round(max_amt, 2),
        is_variable=is_variable,
        frequency="monthly",
        occurrences=len(rows),
        last_date=last,
        next_expected_date=next_date,
        confidence=round(confidence, 2),
        category=rows["category"].iloc[-1],
        account=rows["account"].iloc[-1],
    )


def _dismissed_merchants(db: Database) -> tuple[set[str], list[tuple[str, float]]]:
    """Returns (merchants dismissed entirely, [(merchant, amount), ...] for
    merchants where only one specific amount-cluster was dismissed)."""
    try:
        df = db.df("SELECT merchant, amount FROM cash_flow_dismissed_merchants")
    except Exception:
        return set(), []
    whole = set(df.loc[df["amount"].isna(), "merchant"].tolist())
    clustered = [
        (r["merchant"], r["amount"]) for _, r in df.loc[df["amount"].notna()].iterrows()
    ]
    return whole, clustered


def _is_cluster_dismissed(
    merchant_key: str, cluster_amount: float, dismissed: list[tuple[str, float]]
) -> bool:
    return any(
        m == merchant_key and abs(cluster_amount - a) / max(a, 0.01) <= _AMOUNT_TOLERANCE
        for m, a in dismissed
    )


def dismiss_merchant(db: Database, merchant: str, amount: Optional[float] = None) -> None:
    """Dismiss a merchant entirely (amount=None), or just the amount-cluster closest
    to `amount` (for two same-named merchants where only one should be hidden)."""
    db.execute("""
        INSERT INTO cash_flow_dismissed_merchants (merchant, amount) VALUES (?, ?)
        ON CONFLICT (merchant, amount) DO NOTHING
    """, [merchant, amount])


def undismiss_merchant(db: Database, merchant: str, amount: Optional[float] = None) -> None:
    if amount is None:
        db.execute(
            "DELETE FROM cash_flow_dismissed_merchants WHERE merchant = ? AND amount IS NULL",
            [merchant],
        )
    else:
        db.execute(
            "DELETE FROM cash_flow_dismissed_merchants WHERE merchant = ? AND amount = ?",
            [merchant, amount],
        )
