"""Spec C's rule on hand-made sessions: signal, side, neighbours and missing data (AC9)."""

from __future__ import annotations

from datetime import date, time

import pytest
from research.intraday.bars import Minute, Session
from research.intraday.simulate import FLAT_EARLY, FLAT_MISSING, FLAT_SIGNAL, LONG, SHORT, decide

from research.intraday import momentum as m

C1 = m.params_from({})
C2 = m.params_from({"short": True})
DAY = date(2016, 3, 14)


def session(  # noqa: PLR0913 - one argument per price the rule reads
    at_959: float = 101.0,
    *,
    open_930: float = 100.0,
    at_1029: float = 101.0,
    close: float = 102.0,
    drop: tuple[time, ...] = (),
    early: bool = False,
) -> Session:
    minutes = {
        time(9, 30): Minute(open_930, 100.2, 1),
        time(9, 59): Minute(100.4, at_959, 1),
        time(10, 29): Minute(100.8, at_1029, 1),
        time(15, 30): Minute(101.5, 101.6, 1),
        time(15, 45): Minute(101.7, 101.8, 1),
    }
    return Session(DAY, close, {t: b for t, b in minutes.items() if t not in drop}, early)


PREVIOUS = Session(date(2016, 3, 11), 100.0)


def test_r1_is_the_0959_close_over_the_previous_official_close() -> None:
    v = m.view(session(at_959=101.0), 100.0, C1.signal_at)
    assert m.signal(v, C1) == pytest.approx(0.01)


def test_c1_buys_when_the_morning_rose() -> None:
    assert decide([PREVIOUS, session(at_959=100.5)], 1, C1) == (LONG, 1)


def test_c1_stays_flat_when_the_morning_fell() -> None:
    assert decide([PREVIOUS, session(at_959=99.5)], 1, C1) == (FLAT_SIGNAL, 0)


def test_c2_sells_short_when_the_morning_fell() -> None:
    assert decide([PREVIOUS, session(at_959=99.5)], 1, C2) == (SHORT, -1)


def test_an_unchanged_morning_is_flat_for_both() -> None:
    assert decide([PREVIOUS, session(at_959=100.0)], 1, C2) == (FLAT_SIGNAL, 0)


def test_the_no_gap_neighbour_measures_from_the_0930_open() -> None:
    # the price is up on the previous close but down on the open: the neighbour stays flat
    p = m.params_from({"signal_from": "open"})
    assert decide([PREVIOUS, session(at_959=100.5, open_930=101.0)], 1, p) == (FLAT_SIGNAL, 0)


def test_the_1030_neighbour_reads_the_1029_bar() -> None:
    p = m.params_from({"signal_at": "10:30"})
    assert decide([PREVIOUS, session(at_959=99.0, at_1029=100.5)], 1, p) == (LONG, 1)


def test_the_1545_neighbour_needs_the_1545_bar() -> None:
    p = m.params_from({"entry": "15:45"})
    assert decide([PREVIOUS, session(drop=(time(15, 45),))], 1, p) == (FLAT_MISSING, 0)


def test_a_missing_0959_bar_is_flat() -> None:
    assert decide([PREVIOUS, session(drop=(time(9, 59),))], 1, C1) == (FLAT_MISSING, 0)


def test_a_missing_1530_bar_is_flat() -> None:
    assert decide([PREVIOUS, session(drop=(time(15, 30),))], 1, C1) == (FLAT_MISSING, 0)


def test_a_missing_0930_bar_is_flat_for_the_no_gap_neighbour() -> None:
    p = m.params_from({"signal_from": "open"})
    assert decide([PREVIOUS, session(drop=(time(9, 30),))], 1, p) == (FLAT_MISSING, 0)


def test_the_first_session_has_no_previous_close_and_is_flat() -> None:
    assert decide([session()], 0, C1) == (FLAT_MISSING, 0)


def test_an_early_close_is_flat_whatever_the_signal() -> None:
    assert decide([PREVIOUS, session(at_959=105.0, early=True)], 1, C1) == (FLAT_EARLY, 0)


def test_the_unconditional_version_is_long_even_after_a_falling_morning() -> None:
    p = m.params_from({"always_long": True})
    assert decide([PREVIOUS, session(at_959=95.0)], 1, p) == (LONG, 1)


def test_the_view_holds_only_bars_that_started_before_the_signal_time() -> None:
    s = session()
    v = m.view(Session(s.day, s.close, {**s.minutes, time(10, 0): Minute(1, 1, 1)}), 100.0, time(10, 0))
    assert sorted(v.minutes) == [time(9, 30), time(9, 59)]


@pytest.mark.parametrize(
    "raw",
    [
        {"signal_from": "midday"},
        {"signal_at": "09:30"},
        {"entry": "16:00"},
        {"signal_at": "15:31", "entry": "15:30"},
        {"signal_at": 10},
        {"stop": 0.02},
        {"short": "false"},
    ],
)
def test_parameters_outside_the_rule_are_refused(raw: dict[str, object]) -> None:
    with pytest.raises((ValueError, TypeError)):
        m.params_from(raw)


def test_an_unknown_intraday_strategy_is_refused() -> None:
    with pytest.raises(KeyError, match="unknown intraday strategy"):
        m.build("overnight", {})
