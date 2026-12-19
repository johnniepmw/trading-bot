"""The daily equity curve, hand-computed: interest, trade returns and costs (AC9)."""

from __future__ import annotations

from datetime import date, time

import pytest
from research.criteria import NO_INTEREST, CashRate
from research.intraday.bars import Minute, Session
from research.intraday.simulate import (
    FLAT_EARLY,
    FLAT_SIGNAL,
    LONG,
    SHORT,
    same_positions_when_poisoned,
    simulate,
)

from research.intraday import momentum as m

C1 = m.params_from({})
C2 = m.params_from({"short": True})


def day(d: date, close: float, at_959: float, entry: float = 100.0, *, early: bool = False) -> Session:
    # the entry bar closes 7 above its open, so a fill at its close would show in every figure
    minutes = {time(9, 59): Minute(at_959, at_959, 1), time(15, 30): Minute(entry, entry + 7, 1)}
    return Session(d, close, minutes, early)


# Thursday 2015-12-31 anchors; Monday 2016-01-04 up, Tuesday down, Wednesday an early close
SESSIONS = [
    Session(date(2015, 12, 31), 100.0),
    day(date(2016, 1, 4), close=101.0, at_959=100.5),  # r1 > 0: long 100 -> 101
    day(date(2016, 1, 5), close=99.0, at_959=100.0),  # r1 < 0 against 101: C2 short 100 -> 99
    day(date(2016, 1, 6), close=120.0, at_959=150.0, early=True),
]


def test_a_long_day_earns_the_move_less_a_cost_on_each_sides_notional() -> None:
    sim = simulate(SESSIONS[:2], C1, start=date(2016, 1, 4), cost=0.001, rate=NO_INTEREST, initial=1000.0)
    # 1000 * (1 + 0.01) - 1000 * 0.001 * (1 + 1.01)
    assert sim.equity == pytest.approx([1000.0, 1010.0 - 2.01])
    assert sim.days == [date(2015, 12, 31), date(2016, 1, 4)]
    assert (sim.costs, sim.traded) == pytest.approx((2.01, 2010.0))


def test_a_short_day_earns_the_fall() -> None:
    sim = simulate(SESSIONS[:3], C2, start=date(2016, 1, 4), cost=0.0, rate=NO_INTEREST, initial=1000.0)
    assert sim.equity == pytest.approx([1000.0, 1010.0, 1010.0 * 1.01])
    assert sim.outcomes == {LONG: 1, SHORT: 1}


def test_flat_days_and_early_closes_stay_in_the_series_unchanged_without_interest() -> None:
    sim = simulate(SESSIONS, C1, start=date(2016, 1, 4), cost=0.0, rate=NO_INTEREST, initial=1000.0)
    assert sim.equity == pytest.approx([1000.0, 1010.0, 1010.0, 1010.0])
    assert sim.outcomes == {LONG: 1, FLAT_SIGNAL: 1, FLAT_EARLY: 1}


def test_cash_earns_the_previous_sessions_rate_per_calendar_day_before_the_trade() -> None:
    rate = CashRate((date(2015, 1, 1),), (0.0365,))  # 0.01% a day
    sim = simulate(SESSIONS[:3], C1, start=date(2016, 1, 4), cost=0.0, rate=rate, initial=1000.0)
    after_weekend = 1000.0 * (1 + 0.0001 * 4)  # Thursday to Monday
    first = after_weekend * 1.01
    assert sim.equity == pytest.approx([1000.0, first, first * 1.0001])


def test_the_1545_neighbour_fills_at_the_1545_bars_open() -> None:
    late = Session(date(2016, 1, 4), 101.0, {**SESSIONS[1].minutes, time(15, 45): Minute(100.5, 90.0, 1)})
    p = m.params_from({"entry": "15:45"})
    sim = simulate([SESSIONS[0], late], p, start=date(2016, 1, 4), cost=0.0, rate=NO_INTEREST, initial=1000.0)
    assert sim.equity == pytest.approx([1000.0, 1000.0 * 101.0 / 100.5])


def test_a_rate_change_applies_from_the_session_after_it() -> None:
    # the new rate is set on Monday: the weekend accrues at Thursday's rate, Monday to Tuesday at Monday's
    rate = CashRate((date(2015, 1, 1), date(2016, 1, 4)), (0.0365, 0.073))
    sim = simulate(SESSIONS[:3], C1, start=date(2016, 1, 4), cost=0.0, rate=rate, initial=1000.0)
    first = 1000.0 * (1 + 0.0001 * 4) * 1.01
    assert sim.equity == pytest.approx([1000.0, first, first * 1.0002])


def test_without_a_session_before_the_window_the_curve_starts_at_the_first_sessions_close() -> None:
    # the first session has no previous close, so the rule can't trade it: the curve starts there
    sim = simulate(SESSIONS[1:3], C2, start=date(2016, 1, 4), cost=0.0, rate=NO_INTEREST, initial=1000.0)
    assert sim.days == [date(2016, 1, 4), date(2016, 1, 5)]
    assert sim.equity == pytest.approx([1000.0, 1000.0 * 1.01])


def test_data_starting_well_inside_the_window_is_refused() -> None:
    with pytest.raises(ValueError, match="starts"):
        simulate(SESSIONS[1:3], C1, start=date(2015, 12, 1), cost=0.0, rate=NO_INTEREST, initial=1000.0)


def test_the_curve_needs_a_session_in_the_window() -> None:
    with pytest.raises(ValueError, match="no session"):
        simulate(SESSIONS[:1], C1, start=date(2016, 1, 4), cost=0.0, rate=NO_INTEREST, initial=1000.0)


def test_poisoned_bars_after_the_signal_change_no_position() -> None:
    assert same_positions_when_poisoned(SESSIONS, C2, date(2016, 1, 4))


def test_the_poison_check_catches_a_rule_that_reads_the_close(monkeypatch: pytest.MonkeyPatch) -> None:
    def peeking(s: Session, previous: float | None, at: time) -> m.SessionView:
        return m.SessionView(s.day, previous, {**s.minutes, time(9, 59): Minute(s.close, s.close, 1)})

    monkeypatch.setattr("research.intraday.simulate.view", peeking)
    assert not same_positions_when_poisoned(SESSIONS, C2, date(2016, 1, 4))
