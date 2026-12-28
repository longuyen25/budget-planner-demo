from dataclasses import dataclass, field
from typing import Literal, Optional
from copy import deepcopy
import pandas as pd


# Strategy keys understood by simulate(). All are promo-deadline-aware: deferred-interest
# promos are always paid first by urgency before any strategy touches regular balances.
Strategy = Literal[
    "minimum_only",        # pay only minimums — the "do nothing extra" baseline
    "avalanche",           # extra → highest-APR balance (least total interest)
    "snowball",            # extra → smallest balance (fastest first win)
    "cfi",                 # extra → lowest cash-flow index (balance/min_payment)
    "proportional",        # extra split across balances by share
    "motivated_avalanche", # one early smallest-balance win, then avalanche
]

ALL_STRATEGIES: list[str] = [
    "minimum_only", "avalanche", "snowball", "cfi", "proportional", "motivated_avalanche",
]

# Real card minimums recompute monthly as a percent of the balance (typically this
# month's interest + ~1% of principal), floored at a small dollar amount. Modelling the
# statement's minimum as a fixed constant makes high-APR balances compound forever, so we
# treat the statement value as a floor and recompute a percentage minimum each month.
MIN_PRINCIPAL_PCT = 0.01
MIN_FLOOR = 25.0

STRATEGY_LABELS: dict[str, str] = {
    "minimum_only": "Minimum only (baseline)",
    "avalanche": "Avalanche — highest APR first",
    "snowball": "Snowball — smallest balance first",
    "cfi": "Cash-flow index — free up cash fastest",
    "proportional": "Proportional — split across all",
    "motivated_avalanche": "Motivated avalanche — one quick win, then avalanche",
}


@dataclass
class PromoSegment:
    balance: float
    months_remaining: Optional[int]  # None = no deadline ("until paid off")
    is_deferred_interest: bool
    description: str


@dataclass
class DebtAccount:
    id: int
    name: str
    institution: str
    balance: float          # regular (non-promo) balance
    apr: float              # annual percentage rate as decimal, e.g. 0.24
    min_payment: float
    promos: list[PromoSegment] = field(default_factory=list)

    @property
    def total_balance(self) -> float:
        return self.balance + sum(p.balance for p in self.promos)


@dataclass
class PayoffResult:
    strategy: str
    months: int
    total_interest: float
    total_paid: float
    monthly_schedule: pd.DataFrame   # columns: month, account, institution, interest, payment, principal, balance
    payoff_order: list[str]
    promo_warnings: list[str]        # promos that will expire before payoff


@dataclass
class Recommendation:
    strategy: str
    reason: str
    months: int
    total_interest: float
    interest_saved_vs_min: float
    extra_interest_vs_avalanche: float
    months_to_first_payoff: Optional[int]
    promo_protected: bool                 # True = no deferred-interest promo expires unpaid
    promo_notes: list[str]
    needed_extra_for_promos: Optional[float]  # set when the current extra can't beat a deadline


def _pick_target(active: list[DebtAccount], strategy: str, state: dict) -> DebtAccount:
    """Choose which regular balance the remaining extra goes to this month."""
    if strategy == "avalanche":
        return max(active, key=lambda a: a.apr)
    if strategy == "snowball":
        return min(active, key=lambda a: a.total_balance)
    if strategy == "cfi":
        # Cash Flow Index = balance / min_payment; lower index = clear first (frees cash flow).
        return min(active, key=lambda a: a.total_balance / a.min_payment if a.min_payment > 0 else float("inf"))
    if strategy == "motivated_avalanche":
        # One early smallest-balance win, then switch to avalanche for the rest.
        if not state.get("first_win_done"):
            return min(active, key=lambda a: a.total_balance)
        return max(active, key=lambda a: a.apr)
    # default
    return max(active, key=lambda a: a.apr)


def simulate(accounts: list[DebtAccount],
             extra_monthly: float,
             strategy: Strategy) -> PayoffResult:
    """
    Simulate debt payoff month by month, accounting for promotional balances.

    Promo priority (before any strategy touches regular balance):
      - Deferred interest promos nearing expiry come first.
        Urgency = promo_balance / months_remaining ($ per month needed to clear it).
      - No-deadline 0% promos are paid last (free money, no rush).

    After promos, the remaining extra is applied per `strategy` (see Strategy).
    `minimum_only` ignores `extra_monthly` entirely — the cost-of-doing-nothing baseline.
    """
    accs = deepcopy(accounts)
    for a in accs:
        a.balance = max(0.0, a.balance)
        for p in a.promos:
            p.balance = max(0.0, p.balance)

    effective_extra = 0.0 if strategy == "minimum_only" else extra_monthly

    records = []
    total_interest = 0.0
    total_paid = 0.0
    payoff_order: list[str] = []
    promo_warnings: list[str] = []
    state: dict = {"first_win_done": False}
    month = 0
    MAX_MONTHS = 600

    while any(a.total_balance > 0.01 for a in accs) and month < MAX_MONTHS:
        month += 1
        monthly_rate = lambda a: a.apr / 12

        # Per-account accumulators for this month's amortization row.
        m_interest = {a.id: 0.0 for a in accs}
        m_payment = {a.id: 0.0 for a in accs}

        # ── Accrue interest on regular balances only ──────────────────────────
        for a in accs:
            if a.balance > 0:
                interest = a.balance * monthly_rate(a)
                a.balance += interest
                total_interest += interest
                m_interest[a.id] += interest

        # ── Pay minimums on regular balances ──────────────────────────────────
        # Minimum recomputes each month as max(statement minimum, floor, interest + 1% of
        # balance) so a high-APR balance always at least covers its interest and declines.
        for a in accs:
            if a.balance > 0:
                min_due = max(a.min_payment, MIN_FLOOR, m_interest[a.id] + MIN_PRINCIPAL_PCT * a.balance)
                payment = min(min_due, a.balance)
                a.balance = max(0.0, a.balance - payment)
                total_paid += payment
                m_payment[a.id] += payment

        # ── Apply extra toward urgent promos first ────────────────────────────
        available = effective_extra

        urgent_promos = []
        for a in accs:
            for p in a.promos:
                if p.balance <= 0:
                    continue
                if p.months_remaining is not None and p.months_remaining > 0:
                    urgency = p.balance / p.months_remaining if p.is_deferred_interest else 0.001
                elif p.months_remaining == 0:
                    urgency = float('inf')  # already expired / expiring this month
                else:
                    urgency = 0.0  # no deadline
                urgent_promos.append((urgency, a, p))

        urgent_promos.sort(key=lambda x: (-x[0], not x[2].is_deferred_interest))

        for urgency, acc, promo in urgent_promos:
            if available <= 0:
                break
            applied = min(available, promo.balance)
            promo.balance = max(0.0, promo.balance - applied)
            available -= applied
            total_paid += applied
            m_payment[acc.id] += applied

        # ── Apply remaining extra to regular balances per strategy ────────────
        active_regular = [a for a in accs if a.balance > 0]
        if active_regular and available > 0:
            if strategy == "proportional":
                total_bal = sum(a.balance for a in active_regular)
                for a in active_regular:
                    share = available * (a.balance / total_bal) if total_bal > 0 else 0.0
                    applied = min(share, a.balance)
                    a.balance = max(0.0, a.balance - applied)
                    total_paid += applied
                    m_payment[a.id] += applied
            else:
                target = _pick_target(active_regular, strategy, state)
                applied = min(available, target.balance)
                target.balance = max(0.0, target.balance - applied)
                total_paid += applied
                m_payment[target.id] += applied

        # ── Decrement promo countdown and check expirations ───────────────────
        for a in accs:
            for p in a.promos:
                if p.months_remaining is not None and p.months_remaining > 0:
                    p.months_remaining -= 1
                    if p.months_remaining == 0 and p.balance > 0.01 and p.is_deferred_interest:
                        promo_warnings.append(
                            f"{a.name}: ${p.balance:,.2f} deferred-interest promo expires "
                            f"before payoff (month {month}) — deferred interest will be charged"
                        )
                        # After expiry, unpaid promo balance accrues at the regular APR
                        a.balance += p.balance
                        p.balance = 0.0

        # ── Record per-account amortization rows ──────────────────────────────
        for a in accs:
            pay = round(m_payment[a.id], 2)
            interest = round(m_interest[a.id], 2)
            records.append({
                "month": month,
                "account": a.name,
                "institution": a.institution,
                "interest": interest,
                "payment": pay,
                "principal": round(pay - interest, 2),
                "balance": round(a.total_balance, 2),
            })

        # ── Track payoff order ────────────────────────────────────────────────
        for a in accs:
            if a.total_balance <= 0.01 and a.name not in payoff_order:
                payoff_order.append(a.name)

        # motivated_avalanche: once the first account is cleared, stop chasing the
        # smallest balance and switch to avalanche.
        if strategy == "motivated_avalanche" and payoff_order:
            state["first_win_done"] = True

    schedule = pd.DataFrame(records)
    return PayoffResult(
        strategy=strategy,
        months=month,
        total_interest=round(total_interest, 2),
        total_paid=round(total_paid, 2),
        monthly_schedule=schedule,
        payoff_order=payoff_order,
        promo_warnings=promo_warnings,
    )


def compare(accounts: list[DebtAccount],
            extra_monthly: float) -> tuple[PayoffResult, PayoffResult]:
    return (
        simulate(accounts, extra_monthly, "avalanche"),
        simulate(accounts, extra_monthly, "snowball"),
    )


def simulate_all(accounts: list[DebtAccount], extra_monthly: float) -> dict[str, PayoffResult]:
    """Run every strategy and return {strategy: PayoffResult}."""
    return {s: simulate(accounts, extra_monthly, s) for s in ALL_STRATEGIES}


def _first_payoff_month(result: PayoffResult) -> Optional[int]:
    """Month the first account reaches a zero balance, or None if none clears."""
    sched = result.monthly_schedule
    if sched.empty:
        return None
    cleared = sched[sched["balance"] <= 0.01]
    if cleared.empty:
        return None
    return int(cleared["month"].min())


def recommend_payoff(accounts: list[DebtAccount], extra_monthly: float) -> Recommendation:
    """Pick the optimal method for three goals, in priority order:

    1. Protect deferred-interest promo deadlines (hard constraint).
    2. Minimize interest paid (avalanche is the floor).
    3. Reward motivation — prefer one early win (motivated_avalanche) when it costs
       only marginally more interest than avalanche.
    """
    results = simulate_all(accounts, extra_monthly)
    min_interest = results["minimum_only"].total_interest
    av = results["avalanche"]
    ma = results["motivated_avalanche"]

    # ── 1. Promo-deadline constraint ──────────────────────────────────────────
    # Promos are paid first from the same `available` extra in every non-minimum
    # strategy, so promo_warnings are identical across them — avalanche is representative.
    promo_protected = len(av.promo_warnings) == 0
    needed_extra = None
    if not promo_protected:
        needed_extra = _solve_extra_for_promos(accounts, extra_monthly)

    # ── 2 & 3. Choose between avalanche and motivated_avalanche ────────────────
    extra_interest = round(ma.total_interest - av.total_interest, 2)
    av_first = _first_payoff_month(av)
    ma_first = _first_payoff_month(ma)
    threshold = max(0.05 * av.total_interest, 50.0)

    earlier_win = (
        av_first is not None and ma_first is not None and ma_first < av_first
    )
    if earlier_win and extra_interest <= threshold:
        chosen, result = "motivated_avalanche", ma
        reason = (
            f"Clears your first card in {ma_first} months (vs {av_first} with pure avalanche) "
            f"for only ${extra_interest:,.0f} more interest — an early win to keep you going, "
            f"at almost the lowest possible interest cost."
        )
    else:
        chosen, result = "avalanche", av
        reason = (
            "Pays the least total interest by always attacking your highest-APR balance first."
        )

    interest_saved = round(min_interest - result.total_interest, 2)
    notes = list(av.promo_warnings)
    if promo_protected:
        notes.insert(0, "All deferred-interest promo deadlines are cleared in time — no retroactive interest.")
    elif needed_extra is not None:
        notes.insert(
            0,
            f"⚠ At ${extra_monthly:,.0f}/mo extra a deferred-interest promo expires unpaid. "
            f"Pay about ${needed_extra:,.0f}/mo extra to clear it in time."
        )

    return Recommendation(
        strategy=chosen,
        reason=reason,
        months=result.months,
        total_interest=result.total_interest,
        interest_saved_vs_min=interest_saved,
        extra_interest_vs_avalanche=round(result.total_interest - av.total_interest, 2),
        months_to_first_payoff=_first_payoff_month(result),
        promo_protected=promo_protected,
        promo_notes=notes,
        needed_extra_for_promos=needed_extra,
    )


def _solve_extra_for_promos(accounts: list[DebtAccount], current_extra: float) -> Optional[float]:
    """Smallest extra/month (searched in $25 steps) at which avalanche clears every
    deferred-interest promo before its deadline. None if even a large extra can't."""
    extra = max(current_extra, 0.0)
    step = 25.0
    for _ in range(400):  # up to current + $10k/mo
        extra += step
        if not simulate(accounts, extra, "avalanche").promo_warnings:
            return round(extra, 2)
    return None


def month_one_payments(
    accounts: list[DebtAccount],
    extra_monthly: float,
    strategy: Strategy,
) -> list[dict]:
    """Return recommended payment per account for the current month.

    Mirrors the month-1 logic of simulate() but tracks payment allocation
    instead of balance progression.
    """
    accs = deepcopy(accounts)
    pay = {
        a.id: {"id": a.id, "name": a.name, "balance": a.total_balance,
               "min_payment": 0.0, "extra_payment": 0.0}
        for a in accs
    }
    effective_extra = 0.0 if strategy == "minimum_only" else extra_monthly

    # Accrue interest on regular balances
    for a in accs:
        if a.balance > 0:
            a.balance += a.balance * (a.apr / 12)

    # Pay minimums (percentage-based, matching simulate())
    for a in accs:
        if a.balance > 0:
            interest = a.balance - (a.balance / (1 + a.apr / 12)) if a.apr else 0.0
            min_due = max(a.min_payment, MIN_FLOOR, interest + MIN_PRINCIPAL_PCT * a.balance)
            paid = min(min_due, a.balance)
            a.balance = max(0.0, a.balance - paid)
            pay[a.id]["min_payment"] = paid

    # Allocate extra to urgent promos first
    available = effective_extra
    urgent = []
    for a in accs:
        for p in a.promos:
            if p.balance <= 0:
                continue
            if p.months_remaining is not None and p.months_remaining > 0:
                urgency = (p.balance / p.months_remaining) if p.is_deferred_interest else 0.001
            elif p.months_remaining == 0:
                urgency = float("inf")
            else:
                urgency = 0.0
            urgent.append((urgency, a, p))
    urgent.sort(key=lambda x: (-x[0], not x[2].is_deferred_interest))
    for _, acc, promo in urgent:
        if available <= 0:
            break
        applied = min(available, promo.balance)
        pay[acc.id]["extra_payment"] += applied
        promo.balance -= applied
        available -= applied

    # Apply remaining extra to the strategy target(s)
    active = [a for a in accs if a.balance > 0]
    if active and available > 0:
        if strategy == "proportional":
            total_bal = sum(a.balance for a in active)
            for a in active:
                share = available * (a.balance / total_bal) if total_bal > 0 else 0.0
                pay[a.id]["extra_payment"] += min(share, a.balance)
        else:
            target = _pick_target(active, strategy, {"first_win_done": False})
            pay[target.id]["extra_payment"] += min(available, target.balance)

    return [
        {**pay[a.id], "total": pay[a.id]["min_payment"] + pay[a.id]["extra_payment"]}
        for a in accounts
    ]
