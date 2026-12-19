"""Broad ETF rotation (Spec A, docs/strategies/etf-rotation.md; ADR-0022) as a strategy plug-in.

On each month's last trading day, every eligible bucket is scored by the average of its total
returns over the last 63, 126 and 252 trading days. The four highest scores are held at 25%
each, except that a selected bucket scoring below cash over the same windows stays in cash.
Empty slots are never redistributed. Pure: everything comes from the `MarketView`.
"""

from __future__ import annotations

import bisect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from tradingbot.domain.market import Instrument
from tradingbot.strategy.base import Detail, MarketView, Targets
from tradingbot.strategy.trend import month_end_days

# A bucket is eligible once it has the 253 closes a 252-day total return needs (the spec says
# "252 adjusted closes": it counts the return's days, and a return over 252 days needs one more).
ELIGIBLE_CLOSES = 253
MIN_BUCKETS = 8  # the strategy holds nothing until this many buckets are eligible
DAYS_PER_YEAR = 365  # cash accrues per calendar day, as the backtest engine credits it


@dataclass(frozen=True)
class RotationParams:
    """The spec's rule by default; other values exist only for its logged neighbours."""

    windows: tuple[int, ...] = (63, 126, 252)  # trading days of each total return in the score
    skip: int = 0  # latest sessions left out of the score (a neighbour skips 21)
    top: int = 4  # buckets held
    weight: float = 0.25  # each held bucket's share of equity

    def __post_init__(self) -> None:
        object.__setattr__(self, "windows", tuple(int(w) for w in self.windows))  # a file gives a list
        if not self.windows or min(self.windows) < 1 or self.skip < 0:
            raise ValueError(f"rotation: windows must be positive and skip at least 0 ({self})")
        if self.top < 1 or not (0 < self.weight <= 1) or self.top * self.weight > 1 + 1e-9:
            raise ValueError(f"rotation: {self.top} slots of {self.weight} must fit in equity")

    @property
    def needs(self) -> int:
        """Closes a bucket needs before it is scored: the spec's eligibility, or the windows'."""
        return max(ELIGIBLE_CLOSES, max(self.windows) + self.skip + 1)


def cash_return(rates: Mapping[date, float], start: date, end: date) -> float:
    """Cash's total return from `start` to `end`, compounding each calendar day at the latest
    rate (percent a year) on or before it; before the first rate, no interest."""
    return _cash_return(sorted(rates), rates, start, end)


def _cash_return(days: Sequence[date], rates: Mapping[date, float], start: date, end: date) -> float:
    k = bisect.bisect_right(days, start) - 1
    rate = rates[days[k]] if k >= 0 else 0.0
    growth, cursor = 1.0, start
    for day in days[k + 1 : bisect.bisect_left(days, end)]:
        growth *= (1 + rate / 100 / DAYS_PER_YEAR) ** (day - cursor).days
        cursor, rate = day, rates[day]
    return growth * (1 + rate / 100 / DAYS_PER_YEAR) ** (end - cursor).days - 1


def _score(closes: Sequence[float], params: RotationParams) -> float:
    last = len(closes) - 1 - params.skip
    return sum(closes[last] / closes[last - n] - 1 for n in params.windows) / len(params.windows)


def _cash_score(sessions: Sequence[date], rates: Mapping[date, float], params: RotationParams) -> float:
    days, last = sorted(rates), len(sessions) - 1 - params.skip
    total = sum(_cash_return(days, rates, sessions[last - n], sessions[last]) for n in params.windows)
    return total / len(params.windows)


@dataclass(frozen=True)
class RotationStrategy:
    params: RotationParams = RotationParams()

    @property
    def name(self) -> str:
        return "rotation"

    def warmup_closes(self) -> int:
        return self.params.needs

    def decision_days(self, sessions: Sequence[date]) -> set[date]:
        return month_end_days(sessions)

    def targets(self, view: MarketView) -> Targets:
        p = self.params
        rates = view.cash_rate()
        eligible = [i for i in view.instruments if len(view.bars(i)) >= p.needs]
        scores = {i: _score(view.closes(i), p) for i in eligible}
        cash = {i: _cash_score([b.day for b in view.bars(i)], rates, p) for i in eligible}
        ranked = sorted(eligible, key=lambda i: (-scores[i], -len(view.bars(i)), i.ticker))
        chosen = ranked[: p.top] if len(eligible) >= MIN_BUCKETS else []
        held = {i for i in chosen if scores[i] >= cash[i]}
        weights = {i: (p.weight if i in held else 0.0) for i in view.instruments}
        details: dict[Instrument, dict[str, Detail]] = {
            i: {
                "eligible": i in scores,
                "score": scores.get(i),
                "cash_score": cash.get(i),
                "selected": i in chosen,
                "held": i in held,
            }
            for i in view.instruments
        }
        return Targets(weights, details)
