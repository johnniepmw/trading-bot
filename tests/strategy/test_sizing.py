"""strategy.sizing and portfolio.weights hold identical copies until step 3 (tech-debt.md)."""

from __future__ import annotations

from datetime import date

from hypothesis import given, settings
from hypothesis import strategies as st

from tests.backtest.synthetic import UNIVERSE, market
from tradingbot.portfolio import weights as portfolio
from tradingbot.strategy import sizing

HISTORY = market()
SESSIONS = sorted({b.day for bs in HISTORY.values() for b in bs})


def test_the_constants_match() -> None:
    names = ("SLEEVE_CAP", "VOL_TARGET", "VOL_DAYS", "TRADING_DAYS_PER_YEAR")
    assert [getattr(sizing, n) for n in names] == [getattr(portfolio, n) for n in names]


@settings(max_examples=50, deadline=None)
@given(
    held=st.lists(st.booleans(), min_size=1, max_size=len(UNIVERSE)),
    as_of=st.sampled_from(SESSIONS[100:]),
    target=st.floats(min_value=0.01, max_value=0.5),
)
def test_the_two_copies_size_alike(held: list[bool], as_of: date, target: float) -> None:
    signals = dict(zip(UNIVERSE, held, strict=False))
    returns = {i: sizing.daily_returns(HISTORY[i], as_of) for i in signals}
    assert returns == {i: portfolio.daily_returns(HISTORY[i], as_of) for i in signals}
    assert sizing.sleeve_weights(signals) == portfolio.sleeve_weights(signals)
    sleeves = sizing.sleeve_weights(signals)
    assert sizing.vol_scaled(sleeves, returns, target) == portfolio.vol_scaled(sleeves, returns, target)
