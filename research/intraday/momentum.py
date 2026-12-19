"""Spec C's rule (docs/strategies/spy-intraday-momentum.md): the morning's return decides the
last half-hour's position.

r1 is the close of the bar before the signal time (10:00: the 09:59 bar) over the previous
session's official close, or over the 09:30 bar's open for the no-gap neighbour. Long if r1 > 0;
short if r1 < 0 and the rule shorts; otherwise flat. The position opens at the entry bar's open
and closes at the official close. The rule sees a session cut at the signal time
(`SessionView`), so it can't read a later bar.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from research.intraday.bars import CLOSE, OPEN, Minute, Session

SIGNAL_FROM = frozenset({"previous-close", "open"})


@dataclass(frozen=True)
class MomentumParams:
    signal_from: str = "previous-close"  # or "open": the 09:30 bar's open (no overnight gap)
    signal_at: time = time(10, 0)  # the price at this time: the previous minute bar's close
    entry: time = time(15, 30)  # the entry bar's open
    short: bool = False  # C2: sell short when r1 < 0
    always_long: bool = False  # the unconditional version: long at every entry


def _a_time(value: object) -> time:
    if not isinstance(value, str):
        raise TypeError(f"{value!r} is not a time as 'HH:MM'")
    return time.fromisoformat(value)


def _a_bool(value: object) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{value!r} is not true or false")
    return value


def params_from(raw: Mapping[str, Any]) -> MomentumParams:
    """The rule's parameters from an experiment file, refused outside the regular session."""
    unknown = set(raw) - {"signal_from", "signal_at", "entry", "short", "always_long"}
    if unknown:
        raise ValueError(f"unknown intraday-momentum parameters {sorted(unknown)}")
    p = MomentumParams(
        signal_from=str(raw.get("signal_from", "previous-close")),
        signal_at=_a_time(raw.get("signal_at", "10:00")),
        entry=_a_time(raw.get("entry", "15:30")),
        short=_a_bool(raw.get("short", False)),
        always_long=_a_bool(raw.get("always_long", False)),
    )
    if p.signal_from not in SIGNAL_FROM:
        raise ValueError(f"signal_from is one of {sorted(SIGNAL_FROM)}")
    if not OPEN < p.signal_at <= p.entry < CLOSE:
        raise ValueError("09:30 < signal_at <= entry < 16:00")
    return p


STRATEGIES: Mapping[str, Callable[[Mapping[str, Any]], MomentumParams]] = {"intraday-momentum": params_from}


def build(name: str, raw: Mapping[str, Any]) -> MomentumParams:
    if name not in STRATEGIES:
        raise KeyError(f"unknown intraday strategy {name!r}; known: {sorted(STRATEGIES)}")
    return STRATEGIES[name](raw)


def minute_before(at: time) -> time:
    return (datetime.combine(date.min, at) - timedelta(minutes=1)).time()


@dataclass(frozen=True)
class SessionView:
    """What the rule may see at the signal time: the bars that started before it."""

    day: date
    previous_close: float | None
    minutes: Mapping[time, Minute]


def view(session: Session, previous_close: float | None, at: time) -> SessionView:
    return SessionView(session.day, previous_close, {t: m for t, m in session.minutes.items() if t < at})


def signal(v: SessionView, p: MomentumParams) -> float | None:
    """r1, or None when a price it needs is missing."""
    last = v.minutes.get(minute_before(p.signal_at))
    if p.signal_from == "open":
        first = v.minutes.get(OPEN)
        base = first.open if first is not None else None
    else:
        base = v.previous_close
    if last is None or base is None:
        return None
    return last.close / base - 1


def side(v: SessionView, p: MomentumParams) -> int | None:
    """+1 long, -1 short, 0 flat by the rule; None: flat for missing data."""
    if p.always_long:
        return 1
    r1 = signal(v, p)
    if r1 is None:
        return None
    if r1 > 0:
        return 1
    return -1 if r1 < 0 and p.short else 0
