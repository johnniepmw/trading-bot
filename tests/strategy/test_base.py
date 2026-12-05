"""The strategy contract: targets are checked, and a view never shows the future (AC3)."""

from __future__ import annotations

import math
from datetime import date

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.backtest.synthetic import UNIVERSE, market
from tests.bars import bars
from tradingbot.domain.market import Bar, Instrument
from tradingbot.domain.money import Currency
from tradingbot.strategy.base import MarketView, Targets
from tradingbot.strategy.trend import TrendParams, TrendStrategy, month_end_days

EQ = Instrument("EQ", Currency.GBP)
BD = Instrument("BD", Currency.GBX)
HISTORY = market()
SESSIONS = sorted({b.day for bs in HISTORY.values() for b in bs})


def test_a_view_holds_only_bars_on_or_before_its_day() -> None:
    history = {EQ: bars(EQ, [1.0, 2.0, 3.0, 4.0])}  # 2020-01-01 to 2020-01-06
    view = MarketView(history, date(2020, 1, 2))
    assert view.closes(EQ) == [1.0, 2.0]
    assert [b.day for b in view.bars(EQ)] == [date(2020, 1, 1), date(2020, 1, 2)]
    assert view.sessions() == [date(2020, 1, 1), date(2020, 1, 2)]


def test_a_view_sorts_bars_given_out_of_order() -> None:
    shuffled = list(reversed(bars(EQ, [1.0, 2.0, 3.0])))
    assert MarketView({EQ: shuffled}, date(2020, 1, 3)).closes(EQ) == [1.0, 2.0, 3.0]


def test_an_instrument_with_no_bars_yet_has_an_empty_history() -> None:
    view = MarketView({EQ: bars(EQ, [1.0], start=date(2021, 1, 1))}, date(2020, 12, 31))
    assert view.instruments == (EQ,)
    assert view.bars(EQ) == ()


def test_a_view_cuts_the_cash_rate_too() -> None:
    rates = {date(2020, 1, 1): 0.1, date(2020, 1, 3): 5.0}
    view = MarketView({}, date(2020, 1, 2), rates)
    assert view.cash_rate() == {date(2020, 1, 1): 0.1}
    assert MarketView({}, date(2020, 1, 2)).cash_rate() == {}


@pytest.mark.parametrize("weight", [-0.01, 1.01, math.nan, math.inf])
def test_a_weight_outside_zero_to_one_is_refused(weight: float) -> None:
    with pytest.raises(ValueError, match="not in"):
        Targets({EQ: weight})


def test_weights_summing_above_one_are_refused() -> None:
    with pytest.raises(ValueError, match="above 1"):
        Targets({EQ: 0.6, BD: 0.5})


def test_weights_summing_to_one_with_rounding_are_accepted() -> None:
    assert Targets({EQ: 0.7, BD: 0.3}).weights[BD] == 0.3


def test_details_for_an_instrument_without_a_weight_are_refused() -> None:
    with pytest.raises(ValueError, match="without a weight"):
        Targets({EQ: 0.5}, {BD: {"close": 1.0}})


# --- AC3: a poisoned future bar never changes a decision -------------------------------------
DECISION_DAYS = sorted(d for d in month_end_days(SESSIONS) if SESSIONS.index(d) >= 210)


@settings(max_examples=40, deadline=None)
@given(
    as_of=st.sampled_from(DECISION_DAYS[:-1]),
    poisoned=st.sampled_from(UNIVERSE),
    ahead=st.integers(min_value=1, max_value=60),
    price=st.one_of(st.just(1e-6), st.just(1e9), st.floats(min_value=0.01, max_value=1e6)),
)
def test_a_poisoned_future_bar_never_changes_the_targets(
    as_of: date, poisoned: Instrument, ahead: int, price: float
) -> None:
    strategy = TrendStrategy(TrendParams())
    future = SESSIONS[min(SESSIONS.index(as_of) + ahead, len(SESSIONS) - 1)]
    history = {
        i: [Bar(i, b.day, open=price, close=price) if (i, b.day) == (poisoned, future) else b for b in bs]
        for i, bs in HISTORY.items()
    }
    assert strategy.targets(MarketView(history, as_of)) == strategy.targets(MarketView(HISTORY, as_of))
