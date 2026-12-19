"""Spec B's turn-of-the-month rule (docs/strategies/turn-of-month.md) as a strategy plug-in."""

from __future__ import annotations

from datetime import date

import pytest

from tests.bars import weekdays
from tradingbot.domain.market import Bar, Instrument
from tradingbot.domain.money import Currency
from tradingbot.strategy import registry
from tradingbot.strategy.base import MarketView
from tradingbot.strategy.turn_of_month import TurnParams, TurnStrategy

DAYS = weekdays(date(2020, 1, 1), 70)  # January to early April 2020, weekdays


def sleeve(*tickers: str, days: list[date] = DAYS) -> dict[Instrument, list[Bar]]:
    out = {}
    for ticker in tickers:
        i = Instrument(ticker, Currency.GBP)
        out[i] = [Bar(i, d, 100.0, 100.0) for d in days]
    return out


def test_the_base_rule_decides_on_day_minus_2_and_day_plus_3() -> None:
    # January 2020 ends Fri 31st, so day -2 is Thu 30th; February starts Mon 3rd, so day +3 is Wed 5th
    decided = TurnStrategy().decision_days(DAYS)
    assert {d for d in decided if d < date(2020, 3, 1)} == {
        date(2020, 1, 3),  # January's own day +3 exit (nothing held yet)
        date(2020, 1, 30),
        date(2020, 2, 5),
        date(2020, 2, 27),
    }


def test_entering_at_day_minus_2_decides_a_session_earlier() -> None:
    decided = registry.build("turn-of-month", {"entry": -2}).decision_days(DAYS)
    assert date(2020, 1, 29) in decided and date(2020, 1, 30) not in decided


def test_the_exit_neighbours_decide_on_the_session_before_their_exit_open() -> None:
    three = registry.build("turn-of-month", {"exit": 3}).decision_days(DAYS)
    five = registry.build("turn-of-month", {"exit": 5}).decision_days(DAYS)
    assert date(2020, 2, 4) in three and date(2020, 2, 6) in five


def test_no_entry_is_decided_in_a_month_the_calendar_does_not_finish() -> None:
    decided = TurnStrategy().decision_days(DAYS)  # ends Tue 7 April
    assert max(decided) == date(2020, 4, 3)  # April's day +3 exit; no April entry


def test_a_partial_first_month_decides_nothing_on_the_wrong_side_of_mid_month() -> None:
    days = [d for d in DAYS if d >= date(2020, 1, 23)]  # starts Thu 23 January
    decided = TurnStrategy().decision_days(days)
    assert min(decided) == date(2020, 1, 30)  # January's entry; no "exit" on the 27th


def test_an_entry_decision_holds_each_sleeve_fund_at_25_percent() -> None:
    history = sleeve("VUSA", "VERX", "VUKE", "EMIM")
    targets = TurnStrategy().targets(MarketView(history, date(2020, 1, 30)))
    assert sorted(targets.weights.values()) == [0.25] * 4


def test_an_exit_decision_holds_cash() -> None:
    history = sleeve("VUSA", "VERX", "VUKE", "EMIM")
    targets = TurnStrategy().targets(MarketView(history, date(2020, 2, 5)))
    assert set(targets.weights.values()) == {0.0}


def test_a_fund_without_history_yet_stays_out_and_its_slot_stays_cash() -> None:
    history = sleeve("VUSA", "VERX", "VUKE") | sleeve("EMIM", days=DAYS[40:])
    weights = TurnStrategy().targets(MarketView(history, date(2020, 1, 30))).weights
    assert {i.ticker: w for i, w in weights.items()}["EMIM"] == 0.0
    assert sum(weights.values()) == pytest.approx(0.75)


@pytest.mark.parametrize("params", [{"entry": 0}, {"entry": -7}, {"exit": 1}, {"exit": 7}, {"weight": 0}])
def test_parameters_outside_the_rule_are_refused(params: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="turn-of-month"):
        TurnParams(**params)  # type: ignore[arg-type]
