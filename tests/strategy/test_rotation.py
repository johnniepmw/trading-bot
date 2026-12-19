"""Spec A's broad ETF rotation (docs/strategies/etf-rotation.md) as a strategy plug-in."""

from __future__ import annotations

from datetime import date

import pytest

from tests.bars import weekdays
from tradingbot.domain.market import Bar, Instrument
from tradingbot.domain.money import Currency
from tradingbot.strategy import registry
from tradingbot.strategy.base import MarketView
from tradingbot.strategy.rotation import ELIGIBLE_CLOSES, RotationParams, RotationStrategy, cash_return

DAYS = weekdays(date(2019, 1, 1), 300)


def fund(ticker: str, growth: float, n: int = 300) -> tuple[Instrument, list[Bar]]:
    """A fund whose close grows by `growth` a day over the last `n` of DAYS."""
    instrument = Instrument(ticker, Currency.GBP)
    days = DAYS[-n:]
    return instrument, [
        Bar(instrument, d, 100 * (1 + growth) ** k, 100 * (1 + growth) ** k) for k, d in enumerate(days)
    ]


def view(*funds: tuple[Instrument, list[Bar]], cash: dict[date, float] | None = None) -> MarketView:
    return MarketView(dict(funds), DAYS[-1], cash)


def ten(*growths: float) -> list[tuple[Instrument, list[Bar]]]:
    return [fund(f"F{k}", g) for k, g in enumerate(growths)]


def test_the_four_highest_scores_get_25_percent_each() -> None:
    funds = ten(0.001, 0.002, 0.003, 0.004, 0.005, 0.006, 0.007, 0.008, 0.0005, 0.0001)
    weights = RotationStrategy().targets(view(*funds)).weights
    assert {i.ticker: w for i, w in weights.items() if w} == {"F4": 0.25, "F5": 0.25, "F6": 0.25, "F7": 0.25}


def test_the_score_averages_the_63_126_and_252_day_returns() -> None:
    i, bars = fund("A", 0.001)
    closes = [b.close for b in bars]
    expected = sum(closes[-1] / closes[-1 - n] - 1 for n in (63, 126, 252)) / 3
    details = RotationStrategy().targets(view((i, bars), *ten(*[0.0] * 7))).details
    assert details[i]["score"] == pytest.approx(expected)


def test_a_selected_fund_scoring_below_cash_is_held_as_cash() -> None:
    funds = ten(0.00001, 0.00002, 0.0004, 0.0005, -0.001, -0.001, -0.001, -0.001, -0.001, -0.001)
    weights = RotationStrategy().targets(view(*funds, cash={date(2018, 1, 1): 5.0})).weights
    # 5% a year beats the two slowest funds' scores, so their slots stay empty, never redistributed
    assert sorted(w for w in weights.values() if w) == [0.25, 0.25]


def test_with_no_interest_a_fund_at_or_above_zero_stays_in() -> None:
    funds = ten(0.0, 0.0, 0.0, 0.0001, -0.001, -0.001, -0.001, -0.001, -0.001, -0.001)
    weights = RotationStrategy().targets(view(*funds)).weights
    assert sum(weights.values()) == pytest.approx(1.0)


def test_fewer_than_8_eligible_funds_means_all_cash() -> None:
    funds = [*ten(0.001, 0.002, 0.003, 0.004, 0.005, 0.006, 0.007), fund("NEW", 0.01, n=ELIGIBLE_CLOSES - 1)]
    assert sum(RotationStrategy().targets(view(*funds)).weights.values()) == 0


def test_a_fund_short_of_the_eligible_closes_is_never_chosen() -> None:
    funds = [*ten(*[0.001] * 8), fund("NEW", 0.01, n=ELIGIBLE_CLOSES - 1)]
    weights = RotationStrategy().targets(view(*funds)).weights
    assert weights[funds[-1][0]] == 0


def test_a_tie_goes_to_the_longer_history() -> None:
    long_fund, long_bars = fund("Z_LONG", 0.001)
    short_fund = Instrument("A_SHORT", Currency.GBP)  # sorts first, so only the length can pick Z_LONG
    short_bars = [Bar(short_fund, b.day, b.open, b.close) for b in long_bars[-290:]]  # the same scores
    tops = [fund("T1", 0.002), fund("T2", 0.002), fund("T3", 0.002)]
    funds = [*ten(*[0.0] * 7), (short_fund, short_bars), (long_fund, long_bars), *tops]
    weights = {i.ticker: w for i, w in RotationStrategy().targets(view(*funds)).weights.items()}
    assert (weights["Z_LONG"], weights["A_SHORT"]) == (0.25, 0)


def test_a_fund_with_exactly_253_closes_is_eligible() -> None:
    funds = [*ten(*[0.0] * 7), fund("NEW", 0.002, n=ELIGIBLE_CLOSES)]
    details = RotationStrategy().targets(view(*funds)).details
    assert {i.ticker: d["held"] for i, d in details.items()}["NEW"] is True


def test_cash_compounds_each_rate_over_the_funds_own_window() -> None:
    i, bars = fund("A", 0.001)
    rates = {date(2018, 1, 1): 5.0, DAYS[-50]: 0.0}  # 5% until 49 sessions before the decision
    strategy = registry.build("rotation", {"windows": [63]})
    details = strategy.targets(view((i, bars), *ten(*[0.0] * 7), cash=rates)).details
    assert details[i]["cash_score"] == pytest.approx((1 + 0.05 / 365) ** (DAYS[-50] - DAYS[-64]).days - 1)


def test_cash_skips_the_same_latest_sessions_as_the_score() -> None:
    i, bars = fund("A", 0.001)
    rates = {date(2018, 1, 1): 5.0, DAYS[-10]: 0.0}  # the change falls inside the skipped 21 sessions
    strategy = registry.build("rotation", {"windows": [63], "skip": 21})
    details = strategy.targets(view((i, bars), *ten(*[0.0] * 7), cash=rates)).details
    assert details[i]["cash_score"] == pytest.approx((1 + 0.05 / 365) ** (DAYS[-22] - DAYS[-85]).days - 1)


def test_the_neighbour_with_5_slots_holds_20_percent_each() -> None:
    strategy = registry.build("rotation", {"top": 5, "weight": 0.2})
    weights = strategy.targets(view(*ten(*[0.001 * k for k in range(1, 11)]))).weights
    assert sorted(w for w in weights.values() if w) == [0.2] * 5


def test_skipping_the_latest_days_scores_on_the_closes_before_them() -> None:
    i, bars = fund("A", 0.001)
    closes = [b.close for b in bars][:-21]
    expected = sum(closes[-1] / closes[-1 - n] - 1 for n in (63, 126, 252)) / 3
    details = registry.build("rotation", {"skip": 21}).targets(view((i, bars), *ten(*[0.0] * 7))).details
    assert details[i]["score"] == pytest.approx(expected)


def test_a_single_window_neighbour_scores_on_that_window_alone() -> None:
    i, bars = fund("A", 0.001)
    closes = [b.close for b in bars]
    details = (
        registry.build("rotation", {"windows": [126]}).targets(view((i, bars), *ten(*[0.0] * 7))).details
    )
    assert details[i]["score"] == pytest.approx(closes[-1] / closes[-127] - 1)


def test_cash_compounds_daily_at_each_days_rate() -> None:
    rates = {date(2020, 1, 1): 3.65, date(2020, 1, 3): 0.0}
    assert cash_return(rates, date(2020, 1, 1), date(2020, 1, 5)) == pytest.approx(1.0001**2 - 1)


def test_cash_before_any_rate_earns_nothing() -> None:
    assert cash_return({}, date(2020, 1, 1), date(2021, 1, 1)) == 0.0


def test_it_decides_on_each_months_last_trading_day() -> None:
    days = weekdays(date(2020, 1, 1), 70)
    assert RotationStrategy().decision_days(days) == {date(2020, 1, 31), date(2020, 2, 28), date(2020, 3, 31)}


@pytest.mark.parametrize(
    "params", [{"top": 0}, {"weight": 0.3}, {"windows": []}, {"skip": -1}, {"windows": [0]}]
)
def test_parameters_that_break_the_rule_are_refused(params: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="rotation"):
        RotationParams(**params)  # type: ignore[arg-type]
