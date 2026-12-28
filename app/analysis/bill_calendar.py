"""
Bill calendar — projects recurring charges onto their expected day-of-month within
a target month, and buckets them against the household's paycheck schedule so the
user can see how much cash needs to be on hand before each upcoming payday.

Two income earners, two schedules:
  - "Earner 1": fixed calendar days each month (default 1st and 15th).
  - "Earner 2": biweekly, anchored to a known payday — every 14 days from there,
    in both directions.

Both are stored in app_settings so they survive restarts and can be corrected as
pay dates shift, rather than hardcoded.

Deliberately does NOT touch recurring.py's detection semantics (dashboard and the
Cash Flow tab depend on RecurringItem.amount always meaning "one month's worth");
weekly-cadence detection lives here, self-contained, so nothing else regresses.
"""
import calendar as _calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

import pandas as pd

from app.database.connection import Database
from app.database.queries import get_setting, save_setting
from app.analysis.recurring import RecurringDetector, RecurringItem, normalize_merchant, _EXCLUDE_RE

_DEFAULT_FIXED_PAYDAYS = [1, 15]
_DEFAULT_BIWEEKLY_ANCHOR = "2026-01-02"

_WEEKLY_GAP_MIN, _WEEKLY_GAP_MAX = 5, 9
_WEEKLY_AMOUNT_TOLERANCE = 0.45
_MIN_WEEKLY_OCCURRENCES = 3


@dataclass
class BillOccurrence:
    date: date
    merchant: str
    amount: float
    category: str
    account: str
    frequency: str  # "monthly" | "weekly"


@dataclass
class PayPeriod:
    start: Optional[date]   # None for the period before the month's first payday
    end: date               # the payday itself (or month_end for a trailing period)
    earner: Optional[str]   # None for a trailing period with no payday in the month
    bills: list = field(default_factory=list)

    @property
    def total(self) -> float:
        return sum(b.amount for b in self.bills)


# ── Pay schedule (persisted) ────────────────────────────────────────────────────

def get_pay_schedule(db: Database) -> dict:
    raw_days = get_setting(db, "fixed_paydays") or ",".join(map(str, _DEFAULT_FIXED_PAYDAYS))
    raw_anchor = get_setting(db, "biweekly_payday_anchor") or _DEFAULT_BIWEEKLY_ANCHOR
    return {
        "fixed_paydays": sorted(int(x) for x in raw_days.split(",") if x.strip()),
        "biweekly_anchor": date.fromisoformat(raw_anchor),
    }


def save_pay_schedule(db: Database, fixed_paydays: list[int], biweekly_anchor: date) -> None:
    save_setting(db, "fixed_paydays", ",".join(str(d) for d in sorted(fixed_paydays)))
    save_setting(db, "biweekly_payday_anchor", biweekly_anchor.isoformat())


def get_fixed_paydays_in_range(schedule: dict, start: date, end: date) -> list[date]:
    """Earner 1's fixed calendar-day paydays (e.g. 1st/15th) within [start, end], sorted.

    Separate from get_paydays_in_range's merged multi-earner list — used for the
    "next paycheck period / following paycheck period" view, which is anchored
    on Earner 1's cycle specifically rather than blended with Earner 2's biweekly one.
    """
    paydays: list[date] = []
    month_cursor = date(start.year, start.month, 1)
    while month_cursor <= end:
        last_day = _calendar.monthrange(month_cursor.year, month_cursor.month)[1]
        for day in schedule["fixed_paydays"]:
            pd_date = date(month_cursor.year, month_cursor.month, min(day, last_day))
            if start <= pd_date <= end:
                paydays.append(pd_date)
        month_cursor = (date(month_cursor.year + 1, 1, 1) if month_cursor.month == 12
                         else date(month_cursor.year, month_cursor.month + 1, 1))
    return sorted(paydays)


def get_paydays_in_range(schedule: dict, start: date, end: date) -> list[tuple[date, str]]:
    """Every payday for both earners falling within [start, end], sorted."""
    paydays: list[tuple[date, str]] = []

    month_cursor = date(start.year, start.month, 1)
    while month_cursor <= end:
        last_day = _calendar.monthrange(month_cursor.year, month_cursor.month)[1]
        for day in schedule["fixed_paydays"]:
            pd_date = date(month_cursor.year, month_cursor.month, min(day, last_day))
            if start <= pd_date <= end:
                paydays.append((pd_date, "Earner 1"))
        month_cursor = (date(month_cursor.year + 1, 1, 1) if month_cursor.month == 12
                         else date(month_cursor.year, month_cursor.month + 1, 1))

    anchor = schedule["biweekly_anchor"]
    d = anchor
    while d > start:
        d -= timedelta(days=14)
    while d < start:
        d += timedelta(days=14)
    while d <= end:
        paydays.append((d, "Earner 2"))
        d += timedelta(days=14)

    # Merge earners landing on the same calendar day into one combined row.
    by_date: dict[date, list[str]] = {}
    for pd_date, earner in paydays:
        by_date.setdefault(pd_date, []).append(earner)
    merged = [(d, " + ".join(sorted(set(earners)))) for d, earners in by_date.items()]

    return sorted(merged, key=lambda p: p[0])


def get_extended_paydays(schedule: dict, month_start: date, month_end: date,
                          today: Optional[date] = None,
                          lookahead_days: int = 35) -> list[tuple[date, str]]:
    """Paydays within the month, PLUS each earner's next payday after
    max(month_end, today).

    Bills don't respect calendar-month boundaries — a paycheck received in the
    back half of one month has to cover bills that land in the next month, right
    up until that earner's *next* paycheck actually arrives. The two earners are
    on different schedules, so the one who gets paid later still needs their own
    next payday as the closing boundary — stopping at whichever earner happens to
    be paid first would leave the other's bills uncovered until the user flips to
    next month's view.

    Anchoring on today as well as month_end (rather than month_end alone) means
    that once the currently-displayed month's last payday has come and gone, the
    view keeps extending forward on its own instead of going stale — "how much
    do I need before my next paycheck" should always answer relative to right
    now, not freeze once the calendar page it was opened on is in the past.
    """
    today = today or date.today()
    cutoff = max(month_end, today)
    paydays = get_paydays_in_range(schedule, month_start, cutoff + timedelta(days=lookahead_days))
    known_earners = {"Earner 1", "Earner 2"}
    seen_past_cutoff: set[str] = set()
    result: list[tuple[date, str]] = []
    for pd_date, earner in paydays:
        result.append((pd_date, earner))
        if pd_date > cutoff:
            seen_past_cutoff.update(earner.split(" + "))
            if known_earners <= seen_past_cutoff:
                break
    return result


# ── Weekly-cadence detection (self-contained; recurring.py is monthly-only) ─────

def _detect_weekly_items(db: Database) -> list[dict]:
    df = db.df("""
        SELECT t.name, t.merchant_name,
               COALESCE(t.user_category, t.category_primary, 'Other') AS category,
               t.amount, t.date, a.name AS account
        FROM silver.transactions t
        JOIN silver.accounts a ON t.account_id = a.id
        WHERE NOT t.is_income AND NOT t.is_transfer AND NOT t.pending
    """)
    if df.empty:
        return []

    # Habitual discretionary spending (coffee runs, fast food) clusters at a
    # weekly-ish cadence with a similar amount just from routine, but it isn't a
    # scheduled bill — exclude the categories where that noise dominates.
    df = df[~df["category"].isin(["Dining & Groceries", "Groceries", "Dining", "Shopping", "Transport",
                               "Entertainment", "Healthcare"])]
    df = df[~df["name"].str.contains(_EXCLUDE_RE, na=False)]
    df["display_name"] = df.apply(
        lambda r: r["merchant_name"] if pd.notna(r["merchant_name"])
        else normalize_merchant(r["name"]).title(),
        axis=1,
    )
    df["group_key"] = df["display_name"].str.upper()

    results = []
    for _, group in df.groupby("group_key"):
        group = group.sort_values("date")
        clusters: list[list] = []
        for _, row in group.iterrows():
            amt = row["amount"]
            placed = False
            for cluster in clusters:
                if abs(amt - cluster[0]["amount"]) / max(cluster[0]["amount"], 0.01) <= _WEEKLY_AMOUNT_TOLERANCE:
                    cluster.append(row)
                    placed = True
                    break
            if not placed:
                clusters.append([row])

        for cluster in clusters:
            if len(cluster) < _MIN_WEEKLY_OCCURRENCES:
                continue
            dates = sorted(pd.Timestamp(r["date"]).date() for r in cluster)
            gaps = [(dates[i + 1] - dates[i]).days for i in range(len(dates) - 1)]
            mean_gap = sum(gaps) / len(gaps)
            if not (_WEEKLY_GAP_MIN <= mean_gap <= _WEEKLY_GAP_MAX):
                continue
            amounts = [r["amount"] for r in cluster]
            recent = amounts[-4:]
            results.append({
                "merchant": cluster[-1]["display_name"],
                "amount": round(sum(recent) / len(recent), 2),
                "category": cluster[-1]["category"],
                "account": cluster[-1]["account"],
                "last_date": dates[-1],
                "gap_days": round(mean_gap),
            })
    return results


# ── Projecting recurring items onto a specific month ────────────────────────────

# Manual day-of-month overrides for bills whose real-world due date has changed
# but no transaction has posted on the new date yet — the detector can only see
# history, so a just-made change (a new autopay date, a servicer switch) has to
# be pinned here until a real charge on the new day makes it self-correcting.
# Key: uppercase substring matched against the recurring item's merchant name.
_DAY_OVERRIDES: dict[str, int] = {
    # "EXAMPLE LENDER": 17,  # autopay moved to the 17th of each month
}


def _resolve_day(item) -> int:
    for key, day in _DAY_OVERRIDES.items():
        if key in item.merchant.upper():
            return day
    return item.last_date.day


def _project_monthly(item, month_start: date, month_end: date) -> list[date]:
    """One occurrence per calendar month touched by [month_start, month_end] —
    the view can span into the next month when a pay period is extended past
    month_end, so a single-month check would silently drop those occurrences.

    Uses last_date.day (or a manual override, see _DAY_OVERRIDES) rather than
    next_expected_date (mean-gap-projected) — monthly bills almost always
    recur on the same calendar day every month, and a single missing/ungapped
    month in the import history skews the average gap used to compute
    next_expected_date, drifting the projected day away from the real,
    consistent billing date. The most recent real charge's day is a far more
    reliable signal than an average across gaps that shouldn't exist.
    """
    occs = []
    target_day = _resolve_day(item)
    cursor = date(month_start.year, month_start.month, 1)
    while cursor <= month_end:
        last_day = _calendar.monthrange(cursor.year, cursor.month)[1]
        day = min(target_day, last_day)
        occ = date(cursor.year, cursor.month, day)
        if month_start <= occ <= month_end:
            occs.append(occ)
        cursor = (date(cursor.year + 1, 1, 1) if cursor.month == 12
                  else date(cursor.year, cursor.month + 1, 1))
    return occs


def _project_weekly(item: dict, month_start: date, month_end: date) -> list[date]:
    gap = timedelta(days=item["gap_days"])
    d = item["last_date"]
    while d > month_start:
        d -= gap
    while d < month_start:
        d += gap
    dates = []
    while d <= month_end:
        if d >= month_start:
            dates.append(d)
        d += gap
    return dates


# Weekly-only staleness guard. Monthly items deliberately aren't filtered this
# way — several real bills sit on accounts that stopped syncing or land in a smaller amount-cluster than their main history, so
# a blanket "hasn't recurred in N days" check throws out real, still-active bills
# along with genuinely-dead ones. Weekly items don't have that excuse: 3+ tightly
# spaced charges from months ago with nothing since is a discontinued pattern,
# not a sync gap — a real weekly bill would have posted dozens of times by now.
_MAX_STALE_DAYS_WEEKLY = 21

# Self-directed transfers into the user's own savings — not a bill with any
# bounce risk, so they don't belong in a "cash needed to cover charges" view.
_EXCLUDED_CATEGORIES = {"Emergency Savings"}


def get_bill_occurrences(db: Database, month_start: date, month_end: date,
                          min_confidence: float = 0.5,
                          today: Optional[date] = None) -> list[BillOccurrence]:
    today = today or date.today()
    occurrences: list[BillOccurrence] = []
    seen_merchants: set[str] = set()

    for item in RecurringDetector(db).detect_recurring():
        seen_merchants.add(item.merchant.upper())
        if item.confidence < min_confidence or item.category in _EXCLUDED_CATEGORIES:
            continue
        for d in _project_monthly(item, month_start, month_end):
            occurrences.append(BillOccurrence(
                d, item.merchant, item.amount, item.category, item.account, "monthly"))

    for item in _detect_weekly_items(db):
        if (today - item["last_date"]).days > _MAX_STALE_DAYS_WEEKLY:
            continue
        if item["category"] in _EXCLUDED_CATEGORIES:
            continue
        for d in _project_weekly(item, month_start, month_end):
            occurrences.append(BillOccurrence(
                d, item["merchant"], item["amount"], item["category"], item["account"], "weekly"))

    for item in _seed_single_occurrence_bills(db, seen_merchants):
        if item.category in _EXCLUDED_CATEGORIES:
            continue
        for d in _project_monthly(item, month_start, month_end):
            occurrences.append(BillOccurrence(
                d, item.merchant, item.amount, item.category, item.account, "monthly"))

    return sorted(occurrences, key=lambda o: o.date)


# Categories known to be a fixed monthly obligation by definition — worth
# projecting forward even with only one real transaction on record, rather than
# waiting for RecurringDetector's 2-occurrence minimum to catch up.
_SEED_MONTHLY_CATEGORIES = {"Debt Payment Plan"}


def _seed_single_occurrence_bills(db: Database, already_detected: set[str]):
    placeholders = ",".join("?" for _ in _SEED_MONTHLY_CATEGORIES)
    df = db.df(f"""
        SELECT COALESCE(t.merchant_name, t.name) AS merchant,
               COALESCE(t.user_category, t.category_primary, 'Other') AS category,
               t.amount, t.date, a.name AS account
        FROM silver.transactions t
        JOIN silver.accounts a ON t.account_id = a.id
        WHERE NOT t.is_income AND NOT t.is_transfer AND NOT t.pending
          AND COALESCE(t.user_category, t.category_primary, 'Other') IN ({placeholders})
        ORDER BY t.date DESC
    """, list(_SEED_MONTHLY_CATEGORIES))
    if df.empty:
        return []

    seeds = []
    for category, group in df.groupby("category"):
        # The largest charge, not the most recent one, is the real recurring
        # obligation - a smaller one-off adjustment/fee landing after it (e.g.
        # a small service fee following the full monthly payment) would
        # otherwise get picked as "the" bill and silently replace the actual one.
        row = group.loc[group["amount"].idxmax()]
        merchant = str(row["merchant"])
        if merchant.upper() in already_detected:
            continue
        last_date = pd.Timestamp(row["date"]).date()
        seeds.append(RecurringItem(
            merchant=merchant, amount=round(float(row["amount"]), 2),
            min_amount=round(float(row["amount"]), 2), max_amount=round(float(row["amount"]), 2),
            is_variable=False, frequency="monthly", occurrences=len(group),
            last_date=last_date, next_expected_date=last_date + timedelta(days=30),
            confidence=1.0, category=category, account=str(row["account"]),
        ))
    return seeds


# ── Bucketing bills against paydays ──────────────────────────────────────────────

def bucket_by_payday(occurrences: list[BillOccurrence], paydays: list[tuple[date, str]],
                      month_start: date, month_end: date) -> list[PayPeriod]:
    """Group bills into the pay period whose payday they must be covered before.

    A bill dated on or before paydays[i] but after paydays[i-1] falls in period i —
    it has to be covered by cash on hand, since that period's paycheck hasn't
    landed yet. Any bills after the last payday in the month form a trailing
    period with no payday to rely on until next month.
    """
    paydays_sorted = sorted(paydays, key=lambda p: p[0])
    periods: list[PayPeriod] = []
    prev_date: Optional[date] = None

    for pd_date, earner in paydays_sorted:
        bills = [o for o in occurrences
                 if (prev_date is None or o.date > prev_date) and o.date <= pd_date]
        periods.append(PayPeriod(start=prev_date, end=pd_date, earner=earner,
                                  bills=sorted(bills, key=lambda o: o.date)))
        prev_date = pd_date

    trailing = [o for o in occurrences if prev_date is None or o.date > prev_date]
    if trailing or not periods:
        periods.append(PayPeriod(start=prev_date, end=month_end, earner=None,
                                  bills=sorted(trailing, key=lambda o: o.date)))

    return periods
