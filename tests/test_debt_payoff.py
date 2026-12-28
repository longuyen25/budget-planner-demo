"""Tests for the extended debt-payoff engine: strategies, amortization, recommendation."""
from app.analysis.debt_payoff import (
    DebtAccount, PromoSegment, simulate, simulate_all, recommend_payoff, ALL_STRATEGIES,
)


def acct(aid, name, balance, apr, minp, promos=None):
    return DebtAccount(aid, name, "Bank", balance, apr, minp, promos or [])


def test_simulate_all_returns_six_strategies():
    res = simulate_all([acct(1, "A", 1000, 0.20, 50)], 100)
    assert set(res) == set(ALL_STRATEGIES)
    assert len(res) == 6


def test_minimum_only_is_the_interest_ceiling():
    accts = [acct(1, "A", 5000, 0.24, 100), acct(2, "B", 2000, 0.18, 50)]
    res = simulate_all(accts, 300)
    baseline = res["minimum_only"].total_interest
    for key in ALL_STRATEGIES:
        # paying extra can never cost MORE interest than paying only minimums
        assert res[key].total_interest <= baseline + 0.01


def test_avalanche_beats_or_ties_snowball_on_interest():
    accts = [acct(1, "Small", 500, 0.10, 25), acct(2, "Big", 5000, 0.30, 120)]
    res = simulate_all(accts, 300)
    assert res["avalanche"].total_interest <= res["snowball"].total_interest + 0.01


def test_amortization_schedule_splits_interest_and_principal():
    r = simulate([acct(1, "A", 1000, 0.24, 50)], 100, "avalanche")
    for col in ["month", "account", "interest", "principal", "payment", "balance"]:
        assert col in r.monthly_schedule.columns
    row = r.monthly_schedule.iloc[0]
    assert abs((row["principal"] + row["interest"]) - row["payment"]) < 0.05


def test_recommend_disqualifies_expiring_deferred_promo():
    promo = PromoSegment(balance=6000, months_remaining=6, is_deferred_interest=True, description="BBY")
    accts = [acct(1, "BBY", 0.0, 0.0, 100, [promo])]
    rec = recommend_payoff(accts, 100)   # $100/mo can't clear $6000 in 6 months
    assert rec.promo_protected is False
    assert rec.needed_extra_for_promos is not None
    assert rec.needed_extra_for_promos > 100


def test_recommend_protects_promo_with_enough_extra():
    promo = PromoSegment(balance=600, months_remaining=6, is_deferred_interest=True, description="BBY")
    accts = [acct(1, "BBY", 0.0, 0.0, 50, [promo])]
    rec = recommend_payoff(accts, 200)   # 200/mo clears 600 well before deadline
    assert rec.promo_protected is True


def test_recommend_quick_win_path_runs_and_is_protected():
    accts = [acct(1, "Tiny", 200, 0.20, 25), acct(2, "Big", 8000, 0.22, 150)]
    rec = recommend_payoff(accts, 400)
    assert rec.promo_protected is True
    assert rec.strategy in ("motivated_avalanche", "avalanche")
    assert rec.months_to_first_payoff is not None
