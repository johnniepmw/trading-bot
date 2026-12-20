"""Spec D's time-of-day rule and its equity curve (research/intraday/time_of_day.py)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time

import pytest
from research.criteria import NO_INTEREST, CashRate
from research.intraday.fx import FxExport

from research.intraday import time_of_day as tod

MONDAY, TUESDAY = date(2020, 1, 6), date(2020, 1, 7)
BASE = tod.TimeOfDayParams()
COST = 0.0001


def at(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour)


def export(opens: dict[datetime, float], before: dict[datetime, float] | None = None) -> FxExport:
    days = sorted(d.date() for d in [*opens, *(before or {})])
    return FxExport("sha", opens, before or {}, days[0], days[-1], len(opens), 0)


ONE_DAY = {at(MONDAY, 2): 1.10, at(MONDAY, 8): 1.09, at(MONDAY, 16): 1.10}


def run(fx: FxExport, start: date = MONDAY, rate: CashRate = NO_INTEREST) -> tod.FxSimulation:
    return tod.simulate(fx, BASE, start=start, cost=COST, rate=rate, initial=1000.0)


def test_the_schedule_defaults_to_the_spec_and_moves_as_a_whole() -> None:
    assert tod.build("eurusd-time-of-day", {}) == BASE
    earlier = tod.params_from({"short_from": "01:00", "long_from": "07:00", "flat_from": "15:00"})
    assert [(leg.side, leg.start, leg.end) for leg in tod.legs(earlier)] == [
        (-1, time(1), time(7)),
        (1, time(7), time(15)),
    ]


@pytest.mark.parametrize(
    "raw",
    [
        {"short_from": "02:30"},
        {"long_from": "01:00"},
        {"flat_from": "18:00"},
        {"short_from": 2},
        {"entry": "02:00"},
    ],
)
def test_a_schedule_off_the_hour_out_of_order_late_or_unknown_is_refused(raw: dict[str, object]) -> None:
    with pytest.raises((ValueError, TypeError)):
        tod.params_from(raw)


def test_an_unknown_strategy_is_refused() -> None:
    with pytest.raises(KeyError):
        tod.build("intraday-momentum", {})


def test_the_morning_short_then_the_afternoon_long_compound_on_the_equity() -> None:
    sim = run(export(ONE_DAY))
    short = -(1.09 / 1.10 - 1) - COST / 1.10
    long = (1.10 / 1.09 - 1) - COST / 1.09
    assert sim.days == [date(2020, 1, 3), MONDAY]
    assert sim.equity[-1] == pytest.approx(1000 * (1 + short) * (1 + long))
    assert sim.legs == {tod.SHORT_LEG: pytest.approx(short), tod.LONG_LEG: pytest.approx(long)}
    assert sim.costs == pytest.approx(1000 * COST / 1.10 + 1000 * (1 + short) * COST / 1.09)


def test_a_leg_without_a_quote_at_its_first_minute_is_skipped() -> None:
    sim = run(export({at(MONDAY, 2): 1.10, at(MONDAY, 16): 1.10}, {at(MONDAY, 8): 1.09}))
    assert sim.outcomes == {
        "morning short: closed at the last quote before 08:00": 1,
        "afternoon long: skipped, no quote at 08:00": 1,
    }
    assert sim.legs[tod.LONG_LEG] == 0


def test_a_leg_without_a_minute_at_its_close_exits_at_the_last_quote_before_it() -> None:
    sim = run(export({at(MONDAY, 2): 1.10, at(MONDAY, 8): 1.09}, {at(MONDAY, 16): 1.12}))
    assert sim.legs[tod.LONG_LEG] == pytest.approx(1.12 / 1.09 - 1 - COST / 1.09)
    assert sim.outcomes["afternoon long: closed at the last quote before 16:00"] == 1


def test_a_leg_the_data_ends_inside_is_skipped() -> None:
    sim = run(export({at(MONDAY, 2): 1.10, at(MONDAY, 8): 1.09}))
    assert sim.outcomes["afternoon long: skipped, the data ends before 16:00"] == 1


def test_weekends_are_flat_and_earn_three_days_of_interest_on_monday() -> None:
    rate = CashRate((date(2020, 1, 1),), (0.0365,))
    sim = run(export({at(MONDAY, 2): 1.1, at(TUESDAY, 2): 1.1}), start=MONDAY, rate=rate)
    assert sim.days == [date(2020, 1, 3), MONDAY, TUESDAY]
    assert sim.equity[1] == pytest.approx(1000 * 1.0003)
    assert sim.equity[2] == pytest.approx(1000 * 1.0003 * 1.0001)


def test_data_starting_after_the_window_is_refused() -> None:
    with pytest.raises(ValueError, match="after the window"):
        run(export(ONE_DAY), start=date(2020, 1, 2))


def test_the_entry_reads_only_its_own_minute() -> None:
    short, long = tod.legs(BASE)
    assert (tod.entry(ONE_DAY, MONDAY, short), tod.entry({}, MONDAY, long)) == ((-1, 1.10), None)
    assert tod.same_positions_when_poisoned(export(ONE_DAY), BASE, MONDAY)


def test_the_lookahead_check_catches_a_fill_taken_from_a_later_minute() -> None:
    def peeking(quotes: Mapping[datetime, float], day: date, leg: tod.Leg) -> tuple[int, float] | None:
        later = quotes.get(datetime.combine(day, leg.end))
        return None if later is None else (leg.side, later)

    assert not tod.same_positions_when_poisoned(export(ONE_DAY), BASE, MONDAY, decide=peeking)


def test_poisoned_quotes_scale_from_the_cut_on() -> None:
    scaled = tod._Scaled(ONE_DAY, at(MONDAY, 8), 2.0)
    assert (scaled[at(MONDAY, 2)], scaled[at(MONDAY, 16)], len(scaled)) == (1.10, 2.20, 3)
