"""A daily equity curve from the intraday rule: GBP account, 100% notional, cash interest, costs.

Each session from the window's start: the equity first earns the cash rate for the calendar
days since the previous session (as the daily runner credits it), then a position, if any,
earns its signed move from the entry bar's open to the official close on the whole equity
(a GBP-per-point bet: no FX), paying the per-side cost on the entry notional and on the exit
notional. Early closes, sessions missing a price the rule needs, and the first session (no
previous close) are flat. The curve starts at the close of the session before the window, so
the first session's trade counts; or, when the data starts in the window, at its first session's
close, a session the rule can't trade.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date

from research.criteria import CashRate
from research.intraday.bars import Minute, Session
from research.intraday.momentum import MomentumParams, side, view

LONG, SHORT = "long", "short"
MAX_LATE_START = 4  # calendar days: data may start after the window's start date by a weekend or holiday
FLAT_SIGNAL, FLAT_EARLY, FLAT_MISSING = "flat: signal", "flat: early close", "flat: missing bar"


@dataclass(frozen=True)
class Simulation:
    days: list[date]
    equity: list[float]
    outcomes: Counter[str]  # each window session's outcome
    traded: float  # entry plus exit notional, in pounds
    costs: float  # in pounds


def decide(sessions: Sequence[Session], k: int, p: MomentumParams) -> tuple[str, int]:
    """Session k's outcome and position (+1, -1 or 0)."""
    s = sessions[k]
    if s.early_close:
        return FLAT_EARLY, 0
    previous = sessions[k - 1].close if k > 0 else None
    chosen = side(view(s, previous, p.signal_at), p)
    if chosen is None or (chosen and p.entry not in s.minutes):
        return FLAT_MISSING, 0
    return {1: LONG, -1: SHORT, 0: FLAT_SIGNAL}[chosen], chosen


def first_index(sessions: Sequence[Session], start: date) -> int:
    """The first window session to trade; the session before it anchors the curve. When the data
    starts in the window, its first session has no previous close, can't trade, and anchors."""
    k = next((k for k, s in enumerate(sessions) if s.day >= start), None)
    if k is None or (k == 0 and len(sessions) < 2):  # noqa: PLR2004 - an anchor and a session
        raise ValueError(f"the data has no session to trade from {start}")
    if k == 0 and (sessions[0].day - start).days > MAX_LATE_START:
        raise ValueError(f"the data starts {sessions[0].day}, after the window's start {start}")
    return max(k, 1)


def simulate(  # noqa: PLR0913 - one run's inputs
    sessions: Sequence[Session],
    p: MomentumParams,
    *,
    start: date,
    cost: float,
    rate: CashRate,
    initial: float,
) -> Simulation:
    k0 = first_index(sessions, start)
    days, equity = [sessions[k0 - 1].day], [initial]
    outcomes: Counter[str] = Counter()
    traded = paid = 0.0
    for k in range(k0, len(sessions)):
        before, s = sessions[k - 1], sessions[k]
        value = equity[-1] * (1 + rate.on(before.day) * (s.day - before.day).days / 365)
        outcome, position = decide(sessions, k, p)
        outcomes[outcome] += 1
        if position:
            move = s.close / s.minutes[p.entry].open
            fees = value * cost * (1 + move)
            traded += value * (1 + move)
            paid += fees
            value += position * value * (move - 1) - fees
        days.append(s.day)
        equity.append(value)
    return Simulation(days, equity, outcomes, traded, paid)


def _poisoned(s: Session, p: MomentumParams, factor: float) -> Session:
    def scaled(m: Minute) -> Minute:
        return Minute(m.open * factor, m.close * factor, m.volume)

    minutes = {t: (m if t < p.signal_at else scaled(m)) for t, m in s.minutes.items()}
    return replace(s, close=s.close * factor, minutes=minutes)


def same_positions_when_poisoned(sessions: Sequence[Session], p: MomentumParams, start: date) -> bool:
    """Lookahead check on real data: each window session's position is the same when its bars
    from the signal time on and its close are scaled up or down (the previous close, which the
    rule may read, is kept)."""
    k0 = first_index(sessions, start)
    for k in range(k0, len(sessions)):
        expected = decide(sessions, k, p)[1]
        for factor in (0.5, 2.0):
            if decide([sessions[k - 1], _poisoned(sessions[k], p, factor)], 1, p)[1] != expected:
                return False
    return True
