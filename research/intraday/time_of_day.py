"""Spec D's rule (docs/strategies/eurusd-time-of-day.md), and its daily equity curve.

Each New York weekday: short EUR/USD from `short_from` to `long_from`, long from `long_from` to
`flat_from`, flat otherwise and at weekends; the stability neighbours move the whole schedule
an hour. A leg fills at the mid of its boundary's first minute (`fx.FxExport.opens`); a leg
whose first minute has no quote is skipped (the spec's missing-data rule), and one whose
closing boundary has no minute closes at the last quote before it (`before`: its own first
minute at the latest). Each leg is one round trip and pays `cost` (US dollars per euro: the
spread) on its entry notional. A position earns EUR/USD's percentage move on 100% of the GBP
equity (a GBP-per-point bet: no FX), the morning leg first; the whole equity earns the cash rate
for the calendar days since the previous weekday. The curve starts at the weekday before the
window's start.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from research.criteria import CashRate
from research.intraday.fx import WEEKEND, FxExport

SHORT_LEG, LONG_LEG = "morning short", "afternoon long"
LATEST_FLAT = time(17, 0)  # 22:00 UK most of the year: IG's funding time; flat by then


@dataclass(frozen=True)
class TimeOfDayParams:
    short_from: time = time(2, 0)
    long_from: time = time(8, 0)
    flat_from: time = time(16, 0)


@dataclass(frozen=True)
class Leg:
    name: str
    side: int  # +1 long, -1 short
    start: time
    end: time


def _an_hour(value: object) -> time:
    if not isinstance(value, str):
        raise TypeError(f"{value!r} is not a time as 'HH:MM'")
    at = time.fromisoformat(value)
    if at.minute or at.second:
        raise ValueError(f"{value}: the schedule's boundaries are whole New York hours")
    return at


def params_from(raw: Mapping[str, Any]) -> TimeOfDayParams:
    """The schedule from an experiment file: whole hours in order, flat by 17:00 New York."""
    unknown = set(raw) - {"short_from", "long_from", "flat_from"}
    if unknown:
        raise ValueError(f"unknown time-of-day parameters {sorted(unknown)}")
    p = TimeOfDayParams(
        short_from=_an_hour(raw.get("short_from", "02:00")),
        long_from=_an_hour(raw.get("long_from", "08:00")),
        flat_from=_an_hour(raw.get("flat_from", "16:00")),
    )
    if not p.short_from < p.long_from < p.flat_from <= LATEST_FLAT:
        raise ValueError("short_from < long_from < flat_from <= 17:00")
    return p


STRATEGIES: Mapping[str, Callable[[Mapping[str, Any]], TimeOfDayParams]] = {"eurusd-time-of-day": params_from}


def build(name: str, raw: Mapping[str, Any]) -> TimeOfDayParams:
    if name not in STRATEGIES:
        raise KeyError(f"unknown time-of-day strategy {name!r}; known: {sorted(STRATEGIES)}")
    return STRATEGIES[name](raw)


def legs(p: TimeOfDayParams) -> tuple[Leg, Leg]:
    return Leg(SHORT_LEG, -1, p.short_from, p.long_from), Leg(LONG_LEG, 1, p.long_from, p.flat_from)


def entry(quotes: Mapping[datetime, float], day: date, leg: Leg) -> tuple[int, float] | None:
    """The leg's side and entry fill, or None when its first minute has no quote. Only the quote
    at the entry is read."""
    fill = quotes.get(datetime.combine(day, leg.start))
    return None if fill is None else (leg.side, fill)


def weekdays(first: date, last: date) -> Iterator[date]:
    day = first
    while day <= last:
        if day.weekday() < WEEKEND:
            yield day
        day += timedelta(days=1)


def _weekday_before(day: date) -> date:
    day -= timedelta(days=1)
    while day.weekday() >= WEEKEND:
        day -= timedelta(days=1)
    return day


@dataclass(frozen=True)
class FxSimulation:
    days: list[date]
    equity: list[float]
    outcomes: Counter[str]  # each window leg's outcome
    traded: float  # entry plus exit notional, in pounds
    costs: float  # in pounds
    # each leg's compounded return alone, costs paid, no interest
    legs: dict[str, float] = field(default_factory=dict)


def simulate(  # noqa: PLR0913 - one run's inputs
    fx: FxExport,
    p: TimeOfDayParams,
    *,
    start: date,
    cost: float,
    rate: CashRate,
    initial: float,
) -> FxSimulation:
    if fx.first_day > start:
        raise ValueError(f"the data starts {fx.first_day}, after the window's start {start}")
    if fx.last_day < start:
        raise ValueError(f"the data has no weekday to trade from {start}")
    days, equity = [_weekday_before(start)], [initial]
    outcomes: Counter[str] = Counter()
    growth = {leg.name: 1.0 for leg in legs(p)}
    traded = paid = 0.0
    for day in weekdays(start, fx.last_day):
        value = equity[-1] * (1 + rate.on(days[-1]) * (day - days[-1]).days / 365)
        for leg in legs(p):
            opened = entry(fx.opens, day, leg)
            if opened is None:
                outcomes[f"{leg.name}: skipped, no quote at {leg.start:%H:%M}"] += 1
                continue
            (side, price), end = opened, datetime.combine(day, leg.end)
            exit_ = fx.opens.get(end)
            if exit_ is None:
                exit_ = fx.before.get(end)
                if exit_ is None:  # the data ends inside the leg
                    outcomes[f"{leg.name}: skipped, the data ends before {leg.end:%H:%M}"] += 1
                    continue
                outcomes[f"{leg.name}: closed at the last quote before {leg.end:%H:%M}"] += 1
            else:
                outcomes[f"{leg.name}: traded"] += 1
            move, spread = exit_ / price - 1, cost / price
            traded += value * (2 + move)
            paid += value * spread
            growth[leg.name] *= 1 + side * move - spread
            value *= 1 + side * move - spread
        days.append(day)
        equity.append(value)
    return FxSimulation(days, equity, outcomes, traded, paid, {k: g - 1 for k, g in growth.items()})


class _Scaled(Mapping[datetime, float]):
    """Quotes with every price from `cut` on scaled by `factor`."""

    def __init__(self, quotes: Mapping[datetime, float], cut: datetime, factor: float) -> None:
        self._quotes, self._cut, self._factor = quotes, cut, factor

    def __getitem__(self, at: datetime) -> float:
        value = self._quotes[at]
        return value * self._factor if at >= self._cut else value

    def __iter__(self) -> Iterator[datetime]:
        return iter(self._quotes)

    def __len__(self) -> int:
        return len(self._quotes)


def same_positions_when_poisoned(
    fx: FxExport, p: TimeOfDayParams, start: date, decide: Callable[..., tuple[int, float] | None] = entry
) -> bool:
    """Lookahead check on real data: each window leg's side and entry fill are the same when every
    price after its entry minute is scaled up or down. (The schedule reads no price to decide, so
    this guards the fill: a later minute's price can't stand in for the entry's.)"""
    for day in weekdays(start, fx.last_day):
        for leg in legs(p):
            expected = decide(fx.opens, day, leg)
            cut = datetime.combine(day, leg.start) + timedelta(minutes=1)
            for factor in (0.5, 2.0):
                if decide(_Scaled(fx.opens, cut, factor), day, leg) != expected:
                    return False
    return True
